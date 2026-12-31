export interface IconDef {
  paths: string[]
  circles?: Array<{ cx: number; cy: number; r: number }>
}

export const ICON_PATHS = {
  'sidebar-toggle': { paths: ['M4 5h16v14H4zM9 5v14'] },
  home: { paths: ['M3 11.5 12 4l9 7.5M5.5 10v10h13V10'] },
  questions: {
    paths: ['M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21.5zM4 5.5v16M8 7h8M8 11h6'],
  },
  figures: {
    paths: [
      'M4 5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5zm4 4a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zm12 6-4.5-4.5L9 17l-2.5-2.5L4 17',
    ],
  },
  knowledge: { paths: ['M12 3v6M12 9 6 13M12 9l6 4M6 13v6M18 13v6M6 19h12'] },
  exams: { paths: ['M4 4h16v16H4zM8 8h8M8 12h8M8 16h5'] },
  classrooms: {
    paths: [
      'M16 20v-1.5a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4V20M9.5 10.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM17 11a3 3 0 1 0 0-6M21 20v-1.5a4 4 0 0 0-3-3.87',
    ],
  },
  papers: { paths: ['M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h7'] },
  assignments: { paths: ['M7 4h10v3H7zM5 5h2M17 5h2v16H5V5M9 11l1.5 1.5L14 9M9 17h6'] },
  grading: { paths: ['M9 11l3 3L22 4M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11'] },
  analytics: { paths: ['M4 19h16M7 16v-5M12 16V8M17 16v-8'] },
  'public-review': {
    paths: ['M12 3 4.5 6v5.5c0 4.6 3.1 7.9 7.5 9.5 4.4-1.6 7.5-4.9 7.5-9.5V6zM8.5 12l2.2 2.2 4.8-5'],
  },
  settings: { paths: ['M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M7 15v4'] },
  billing: { paths: ['M3 7h18v12H3zM3 10h18M7 15h3'] },
  logout: { paths: ['M10 4H5v16h5M14 8l4 4-4 4M9 12h9'] },
  search: { paths: ['m20 20-3.5-3.5'], circles: [{ cx: 11, cy: 11, r: 7 }] },
} as const satisfies Record<string, IconDef>

export type IconName = keyof typeof ICON_PATHS
