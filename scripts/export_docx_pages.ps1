param(
  [Parameter(Mandatory=$true)][string]$Path,
  [Parameter(Mandatory=$true)][string]$Out
)
$ErrorActionPreference = "Stop"
$word = $null; $doc = $null
try {
  $word = New-Object -ComObject Word.Application
  $word.Visible = $false
  $word.DisplayAlerts = 0
  $doc = $word.Documents.Open($Path, $false, $true, $false)
  $doc.Repaginate()
  $total = $doc.Paragraphs.Count
  "TOTAL=$total PAGES=" + $doc.ComputeStatistics(2)
  $sb = New-Object System.Text.StringBuilder
  [void]$sb.AppendLine("idx,page,in_table,text")
  $i = 0
  foreach ($p in $doc.Paragraphs) {
    $i++
    $r = $p.Range
    $page = $r.Information(3)
    $inT = $r.Information(12)
    $t = $r.Text
    if ($null -eq $t) { $t = "" }
    $t = ($t -replace "[`r`n`a`t]", " ").Trim()
    if ($t.Length -gt 160) { $t = $t.Substring(0, 160) }
    $esc = $t.Replace('"', '""')
    [void]$sb.AppendLine(("{0},{1},{2},""{3}""" -f $i, $page, $inT, $esc))
  }
  [System.IO.File]::WriteAllText($Out, $sb.ToString(), (New-Object System.Text.UTF8Encoding($false)))
  "WROTE=$Out ROWS=$i"
}
finally {
  try { if ($doc -ne $null) { $doc.Close($false) } } catch {}
  try { if ($word -ne $null) { $word.Quit() } } catch {}
}
