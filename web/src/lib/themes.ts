export interface StudioThemeOption {
  id: string;
  label: string;
  swatches: [string, string, string];
}

export const STUDIO_THEMES: StudioThemeOption[] = [
  { id: 'ceramic-teal', label: '青瓷 · 默认', swatches: ['#f7faf9', '#00aabb', '#d9822b'] },
  { id: 'ceramic-dark', label: '深海青瓷', swatches: ['#0f1719', '#38beca', '#e39b43'] },
  { id: 'peach-nendo', label: '乐桃奶油', swatches: ['#fff9f3', '#e65080', '#2d8a68'] },
  { id: 'catppuccin-latte', label: 'Catppuccin Latte', swatches: ['#eff1f5', '#179299', '#df8e1d'] },
  { id: 'catppuccin-mocha', label: 'Catppuccin Mocha', swatches: ['#1e1e2e', '#89b4fa', '#f9e2af'] },
  { id: 'tokyo-night', label: 'Tokyo Night', swatches: ['#1a1b26', '#2ac3de', '#e0af68'] },
  { id: 'nord-light', label: 'Nord Snow', swatches: ['#eceff4', '#5e81ac', '#d08770'] },
  { id: 'nord-dark', label: 'Nord Polar', swatches: ['#2e3440', '#88c0d0', '#ebcb8b'] },
  { id: 'gruvbox-light', label: 'Gruvbox Light', swatches: ['#fbf1c7', '#458588', '#d79921'] },
  { id: 'gruvbox-dark', label: 'Gruvbox Dark', swatches: ['#282828', '#83a598', '#fabd2f'] },
  { id: 'rose-pine-dawn', label: 'Rosé Pine Dawn', swatches: ['#faf4ed', '#286983', '#ea9d34'] },
  { id: 'everforest-light', label: 'Everforest', swatches: ['#fdf6e3', '#35a77c', '#dfa000'] },
  { id: 'kanagawa', label: 'Kanagawa', swatches: ['#1f1f28', '#7e9cd8', '#e6c384'] },
];

export const STUDIO_THEME_STORAGE_KEY = 'studio-theme';

export function getSavedTheme(): string {
  try {
    const val = localStorage.getItem(STUDIO_THEME_STORAGE_KEY);
    if (val && STUDIO_THEMES.some((t) => t.id === val)) {
      return val;
    }
  } catch {
    // ignore storage errors
  }
  return 'ceramic-teal';
}

export function applyStudioTheme(themeId: string): void {
  if (themeId === 'ceramic-teal') {
    delete document.documentElement.dataset.studioTheme;
  } else {
    document.documentElement.dataset.studioTheme = themeId;
  }
  try {
    localStorage.setItem(STUDIO_THEME_STORAGE_KEY, themeId);
  } catch {
    // ignore storage errors
  }
}
