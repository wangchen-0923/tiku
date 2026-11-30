"""Word → PDF 转换（**唯一**入口）。

## 为什么必须有这一层

`.docx` 是**流式**格式，它在磁盘上根本没有「页」这个东西：

· 没有页号 —— Word 打开时按字体、纸张、边距现算分页；
· 没有行坐标 —— 一个段落折几行取决于渲染宽度；
· 内嵌图片不在文本流里 —— 图片挂在 `word/media/*`，正文里只有一个 rId 引用。

而本项目的导入链路（配图归属、页表吸附、框选裁题、卷面预览）
**全部建立在 PDF 的「页 + bbox」之上**。所以 Word 试卷必须先变成 PDF，
否则只能得到一堆没有位置的文字 —— 那正是修复前 `_extract_docx` 的状态：
图片一张都取不到、框选页永远说「没有可用页图」。

## 三档后端（按顺序探测，第一个可用的胜出）

1. **LibreOffice**（`soffice`）—— 跨平台、可并发、无需桌面会话。
   生产镜像（`python:3.12-slim-bookworm`）装 `libreoffice-writer` 即可。
2. **Word COM**（`win32com`）—— Windows 装了 Office 就能用，保真度最高
   （实测 9 张内嵌图全部保留、WMF 公式正确渲染成 PDF 文字与图形）。
3. **PowerShell + Word COM** —— 与 2 等价，但不需要 `pywin32`，
   适合没装 pywin32 的 Windows 开发机（本项目当前就是这种）。

★ 三档都不可用时**抛错**，不静默退回「只读文字」：
  退回纯文字的结果是「题目进来了、图全没了、界面还说导入成功」——
  那正是 AGENTS 2.3 点名的静默降级，也是这次故障的成因。
  错误信息里给替代做法（另存为 PDF 再传）。

## 并发

`parse_job` 是单线程（`max_workers=1`），但页图按需渲染（`ensure_page_asset`）
可能在 Web 线程里同时要转换。Word COM 是**单实例、有状态**的，
两个线程同时 `Documents.Open` 会互相抢焦点甚至弹窗卡死。
所以用模块级锁把转换串行化：一次只转一份。转换本身只有几秒，
串行化的代价远小于「偶发卡死」。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

#: 转换超时（秒）。实测 4 页 Word 热启动约 8 秒；冷启动（首次拉 Word/soffice）
#: 可达 30 秒以上。给到 120 秒是「不误杀慢机器」与「不无限挂住」的折中。
CONVERT_TIMEOUT = 120

#: Word 的 `ExportAsFixedFormat` 第二个参数：17 = `wdExportFormatPDF`。
_WD_EXPORT_FORMAT_PDF = 17

_LOCK = threading.Lock()

#: 探测结果的缓存。`False` 表示「探测过、不可用」，`None` 表示「还没探测」。
_BACKEND: str | None = None
_BACKEND_READY = False


class DocxConvertError(RuntimeError):
    """转换失败。`code` 供上层转成 `ExtractError` / 接口错误码。"""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _env_disabled() -> bool:
    """显式关闭转换（仅用于排障）。

    ★ 默认**不关**。关掉的表现是「Word 试卷只导进文字、图全丢」，
      所以这是一个必须由人主动打开的开关，不能是默认值。
    """
    return str(os.environ.get("ZF_DOCX_RENDER", "")).strip().lower() in (
        "0", "off", "false", "no")


def _find_soffice() -> str | None:
    """找 LibreOffice 可执行文件（`ZF_SOFFICE` 优先）。"""
    env = (os.environ.get("ZF_SOFFICE") or "").strip()
    if env:
        p = Path(env)
        if p.is_file():
            return str(p)
        found = shutil.which(env)
        if found:
            return found
    for name in ("soffice", "libreoffice", "soffice.bin"):
        found = shutil.which(name)
        if found:
            return found
    # Windows 的默认安装路径（PATH 里通常没有）
    if sys.platform == "win32":
        for base in (r"C:\Program Files\LibreOffice\program\soffice.exe",
                     r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
            if Path(base).is_file():
                return base
    return None


def _has_win32com() -> bool:
    try:
        import win32com.client  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def _has_powershell() -> bool:
    return sys.platform == "win32" and shutil.which("powershell") is not None


def detect_backend() -> str:
    """返回可用后端名：`soffice` / `win32com` / `powershell` / `""`。

    探测一次后缓存：每次导入都去 `shutil.which` 一遍没有意义，
    而探测结果在一次进程生命周期内不会变。
    """
    global _BACKEND, _BACKEND_READY
    if _BACKEND_READY:
        return _BACKEND or ""
    name = ""
    if _find_soffice():
        name = "soffice"
    elif _has_win32com():
        name = "win32com"
    elif _has_powershell():
        name = "powershell"
    _BACKEND = name
    _BACKEND_READY = True
    if name:
        logger.info("Word 转换后端：%s", name)
    else:
        logger.warning("Word 转换后端：无（soffice / win32com / powershell 都不可用）")
    return name


def _run(cmd: list[str], *, cwd: str | None = None) -> subprocess.CompletedProcess:
    """跑外部命令，带超时与输出捕获。"""
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True,
        timeout=CONVERT_TIMEOUT,
        # ★ 不让子进程弹窗/抢焦点（Word、soffice 都会）：
        #   Windows 下用 CREATE_NO_WINDOW，其余平台无此参数。
        creationflags=(0x08000000 if sys.platform == "win32" else 0),
    )


def _convert_with_soffice(src: Path, outdir: Path) -> Path:
    exe = _find_soffice()
    if not exe:
        raise DocxConvertError("NO_BACKEND", "soffice 不在 PATH 里")
    # ★ `-env:UserInstallation` 指向临时 profile：
    #   不加它时，若用户已经开着 LibreOffice，转换会连到那个实例上然后
    #   静默什么都不做（退出码仍是 0）—— 这是 soffice 最经典的坑。
    profile = (outdir / "lo-profile").as_uri()
    proc = _run([
        exe, f"-env:UserInstallation={profile}",
        "--headless", "--norestore", "--nolockcheck", "--nodefault",
        "--convert-to", "pdf", "--outdir", str(outdir), str(src),
    ])
    pdf = outdir / (src.stem + ".pdf")
    if not pdf.is_file():
        raise DocxConvertError(
            "CONVERT_FAILED",
            f"soffice 没有产出 PDF（exit={proc.returncode}）："
            f"{(proc.stderr or proc.stdout or '')[:300]}",
        )
    return pdf


def _convert_with_win32com(src: Path, dst: Path) -> Path:
    import pythoncom  # noqa: PLC0415 — 只有走这条后端才需要
    import win32com.client  # noqa: PLC0415

    # ★ 线程池线程里调 COM 必须先 CoInitialize，否则 `DispatchEx` 报
    #   「CoInitialize has not been called」—— 而错误发生在 Open 之前，
    #   看起来像「文件打不开」。
    pythoncom.CoInitialize()
    app = None
    try:
        app = win32com.client.DispatchEx("Word.Application")
        app.Visible = False
        app.DisplayAlerts = 0
        doc = app.Documents.Open(str(src), False, True)
        try:
            doc.ExportAsFixedFormat(str(dst), _WD_EXPORT_FORMAT_PDF)
        finally:
            doc.Close(0)
    finally:
        if app is not None:
            try:
                app.Quit()
            except Exception:  # noqa: BLE001 — 退出失败不影响已产出的文件
                pass
        pythoncom.CoUninitialize()
    if not dst.is_file():
        raise DocxConvertError("CONVERT_FAILED", "Word 没有产出 PDF")
    return dst


def _convert_with_powershell(src: Path, dst: Path) -> Path:
    # ★ 路径用单引号包起来并转义内部单引号：PowerShell 里单引号是字面量，
    #   双引号会展开 `$` —— 中文路径里出现 `$` 的概率不高，但出现了就会
    #   静默变成空串，然后「文件不存在」。
    def q(p: Path) -> str:
        return "'" + str(p).replace("'", "''") + "'"

    script = (
        "$ErrorActionPreference='Stop';"
        "$word=New-Object -ComObject Word.Application;"
        "$word.Visible=$false;$word.DisplayAlerts=0;"
        "try{"
        f"$doc=$word.Documents.Open({q(src)},$false,$true);"
        f"$doc.ExportAsFixedFormat({q(dst)},17);"
        "$doc.Close(0)"
        "}finally{"
        "if($word){$word.Quit();"
        "[System.Runtime.InteropServices.Marshal]::ReleaseComObject($word)|Out-Null}"
        "}"
    )
    proc = _run([
        "powershell", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-Command", script,
    ])
    if not dst.is_file():
        raise DocxConvertError(
            "CONVERT_FAILED",
            f"PowerShell 转换失败（exit={proc.returncode}）："
            f"{(proc.stderr or proc.stdout or '')[:300]}",
        )
    return dst


def _as_pdf_header(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def docx_to_pdf(data: bytes, filename: str = "source.docx") -> bytes:
    """把 docx 字节转成 PDF 字节。

    ★ 返回值**一定**是 PDF 且页数 ≥ 1，否则抛 `DocxConvertError`。
      不做「转换失败就返回原文」—— 上游会拿它当 PDF 渲染，
      错的东西一路绿灯比直接报错贵得多。
    """
    if not data:
        raise DocxConvertError("EMPTY_DOCUMENT", "Word 文件是空的")
    # ★ 先按**魔数**验一次，别把「根本不是 Word」的字节丢给 Word 去试：
    #   坏文件走转换会得到 `CONVERT_FAILED`（"Word 没有产出 PDF"），
    #   那是把「文件坏了」说成「转换器坏了」—— 老师会去反复重试、找管理员。
    #   `FILE_UNREADABLE` 是抽取层的既有公共错误码，前端有对应文案。
    if not is_word_bytes(data):
        raise DocxConvertError(
            "FILE_UNREADABLE",
            "文件头既不是 docx（ZIP）也不是 doc（OLE），可能已损坏或不是 Word 文档",
        )
    if _env_disabled():
        raise DocxConvertError(
            "DISABLED",
            "ZF_DOCX_RENDER=off：Word 不会转成 PDF，图片与框选裁题不可用",
        )
    backend = detect_backend()
    if not backend:
        raise DocxConvertError(
            "NO_BACKEND",
            "服务器没有可用的 Word 转换组件（需要 LibreOffice 或 Microsoft Word）；"
            "请把试卷另存为 PDF 后上传，或联系管理员安装 LibreOffice",
        )

    suffix = Path(filename or "source.docx").suffix or ".docx"
    with _LOCK:
        tmpdir = Path(tempfile.mkdtemp(prefix="zf-docx-"))
        try:
            src = tmpdir / f"source{suffix}"
            src.write_bytes(data)
            dst = tmpdir / "source.pdf"
            if backend == "soffice":
                out = _convert_with_soffice(src, tmpdir)
            elif backend == "win32com":
                out = _convert_with_win32com(src, dst)
            else:
                out = _convert_with_powershell(src, dst)
            pdf = out.read_bytes()
            if not _as_pdf_header(pdf):
                raise DocxConvertError(
                    "CONVERT_FAILED", "转换产物不是 PDF（文件头不对）")
            pages = _count_pages(pdf)
            if pages < 1:
                raise DocxConvertError(
                    "CONVERT_FAILED", f"转换产物页数为 {pages}")
            logger.info("Word → PDF 完成：%s 页，%s 字节（%s）",
                        pages, len(pdf), backend)
            return pdf
        except subprocess.TimeoutExpired as exc:
            raise DocxConvertError(
                "TIMEOUT", f"Word 转换超时（>{CONVERT_TIMEOUT}s）") from exc
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


def _count_pages(pdf: bytes) -> int:
    """数页数。★ 用 PyMuPDF 而不是正则找 `/Type /Page`：

    后者会把 `/Pages` 也算进去（多算 1 页），而页数直接决定切题与页表，
    多一页就会在批次上多出一条空页记录。
    """
    try:
        import pymupdf
    except Exception:  # noqa: BLE001
        return 1
    try:
        doc = pymupdf.open(stream=pdf, filetype="pdf")
    except Exception:  # noqa: BLE001
        return 0
    try:
        return int(doc.page_count)
    finally:
        doc.close()


def is_word_bytes(data: bytes) -> bool:
    """按魔数判断是不是 Office Open XML（docx 是 zip）。

    ★ 不看扩展名：老师把 `.doc` 改名成 `.docx`、或上传 `.doc`（老二进制格式）
      都很常见。老 `.doc` 是 OLE 复合文档（`D0 CF 11 E0`），
      Word/LibreOffice 都能转，所以这里一并认。
    """
    head = data[:8]
    return head[:4] == b"PK\x03\x04" or head == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def ensure_pdf(data: bytes, filename: str = "") -> bytes:
    """**幂等**入口：已经是 PDF 就原样返回，是 Word 就转换。

    给 `pages.ensure_page_asset` 用 —— 它拿到的可能是 docx（存量批次）
    也可能是 PDF（新批次的渲染件）。
    """
    if _as_pdf_header(data):
        return data
    if is_word_bytes(data):
        return docx_to_pdf(data, filename)
    raise DocxConvertError(
        "UNSUPPORTED", "这个源文件既不是 PDF 也不是 Word，无法渲染页图")
