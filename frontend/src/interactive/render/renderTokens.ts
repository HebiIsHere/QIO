/**
 * 轻量画布的设计令牌读取（Phase 3B B）。
 * 颜色 / 字体 / 圆角只从现有 tokens.css 的 CSS 变量读取，这里不出现色值常量。
 */

export const RENDER_TOKEN_VARS = {
  canvas: "--bg-base",
  surface: "--bg-surface",
  elevated: "--bg-elevated",
  inset: "--bg-inset",
  textPrimary: "--text-primary",
  textSecondary: "--text-secondary",
  textStrong: "--text-strong",
  textMuted: "--text-muted",
  borderSubtle: "--border-subtle",
  borderStrong: "--border-strong",
  accent: "--accent",
  link: "--link",
  serif: "--serif",
  sans: "--sans",
  mono: "--mono",
  radius: "--qio-ui-radius",
} as const;

export type RenderTokenKey = keyof typeof RENDER_TOKEN_VARS;
export type RenderTokens = Record<RenderTokenKey, string>;

/** 从现有设计令牌的 getComputedStyle 读取全部值；缺失变量如实留空，不猜色值。 */
export function readRenderTokens(source?: Element | null): RenderTokens {
  const tokens = {} as RenderTokens;
  let style: CSSStyleDeclaration | null = null;
  try {
    const target = source ?? (typeof document !== "undefined" ? document.documentElement : null);
    if (target && typeof getComputedStyle === "function") style = getComputedStyle(target);
  } catch {
    style = null;
  }
  for (const key of Object.keys(RENDER_TOKEN_VARS) as RenderTokenKey[]) {
    const name = RENDER_TOKEN_VARS[key];
    const value = style ? (style.getPropertyValue(name) ?? "") : "";
    tokens[key] = String(value ?? "").trim();
  }
  return tokens;
}

/** 供建立 Canvas 字体：优先 tokens.sans，缺失时退 CSS 通用族。 */
export function fontFamilyFor(tokens: RenderTokens, family: "sans" | "serif" | "mono" | string): string {
  const direct = (tokens as unknown as Record<string, string>)[family];
  if (direct && direct.trim()) return direct;
  return family === 'serif' || family === 'mono' || family === 'sans' ? family : 'sans';
}

/** 把线/块的 token 名（text-primary / var(--text-primary) / textPrimary）解析成实际样式值。 */
export function colorForToken(tokens: RenderTokens, token: string): string {
  const raw = String(token ?? '').trim();
  if (!raw) return tokens.textPrimary || tokens.surface;
  let name = raw;
  const wrapped = /^var\(\s*(--[^\s,]+)\s*\)$/.exec(raw);
  if (wrapped) name = wrapped[1];
  const direct = (tokens as unknown as Record<string, string>)[name];
  if (direct !== undefined) return direct || tokens.textPrimary || tokens.surface;
  const cssName = name.startsWith("--") ? name : "--" + name;
  for (const key of Object.keys(RENDER_TOKEN_VARS) as RenderTokenKey[]) {
    if (RENDER_TOKEN_VARS[key] === cssName) return tokens[key] || tokens.textPrimary || tokens.surface;
  }
  // var(--text-primary) 风格但不在公开映射：仅当 tokens 上有该键时已被 direct 接住；失败安全回退正文色。
  return tokens.textPrimary || tokens.surface;
}
