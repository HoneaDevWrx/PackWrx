"""Brand theme presets and token resolution for PackWrx installers."""

from __future__ import annotations

from dataclasses import dataclass

from packwrx.schema.manifest import ThemeConfig


@dataclass(frozen=True, slots=True)
class ResolvedTheme:
    """Resolved concrete color and typography tokens used by the Qt6 UI."""

    name: str
    is_light: bool
    bg_primary: str
    bg_surface: str
    bg_card: str
    bg_sidebar: str
    bg_input: str
    border: str
    border_strong: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent_primary: str
    accent_secondary: str
    accent_gradient_start: str
    accent_gradient_end: str
    button_text: str
    success: str
    warning: str
    danger: str
    font_family: str
    corner_radius: int


THEME_PRESETS: dict[str, ResolvedTheme] = {
    "honeadevwrx": ResolvedTheme(
        name="honeadevwrx",
        is_light=False,
        bg_primary="#070B16",
        bg_surface="#10182E",
        bg_card="#16213E",
        bg_sidebar="#0B1122",
        bg_input="#090E1C",
        border="#1F2D4D",
        border_strong="#2E4272",
        text_primary="#F8FAFC",
        text_secondary="#DBE4F0",
        text_muted="#94A3B8",
        accent_primary="#38BDF8",
        accent_secondary="#8B5CF6",
        accent_gradient_start="#2563EB",
        accent_gradient_end="#7C3AED",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#F87171",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
    "vibegalaxy": ResolvedTheme(
        name="vibegalaxy",
        is_light=False,
        bg_primary="#0B101B",
        bg_surface="#131B2E",
        bg_card="#172554",
        bg_sidebar="#090D16",
        bg_input="#0F172A",
        border="#1E293B",
        border_strong="#334155",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#94A3B8",
        accent_primary="#38BDF8",
        accent_secondary="#A855F7",
        accent_gradient_start="#0284C7",
        accent_gradient_end="#7C3AED",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#F87171",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
    "vibegalaxy-cli": ResolvedTheme(
        name="vibegalaxy-cli",
        is_light=False,
        bg_primary="#090D16",
        bg_surface="#131B2E",
        bg_card="#1A163A",
        bg_sidebar="#0B101B",
        bg_input="#0F172A",
        border="#1E293B",
        border_strong="#3B3F6E",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#94A3B8",
        accent_primary="#A855F7",
        accent_secondary="#38BDF8",
        accent_gradient_start="#6366F1",
        accent_gradient_end="#A855F7",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#F87171",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
    "cmakevis": ResolvedTheme(
        name="cmakevis",
        is_light=False,
        bg_primary="#0B1220",
        bg_surface="#111A2E",
        bg_card="#16223A",
        bg_sidebar="#090E1A",
        bg_input="#0F172A",
        border="#2B3B59",
        border_strong="#38507A",
        text_primary="#F1F5F9",
        text_secondary="#CBD5E1",
        text_muted="#94A3B8",
        accent_primary="#38BDF8",
        accent_secondary="#34D399",
        accent_gradient_start="#0284C7",
        accent_gradient_end="#059669",
        button_text="#FFFFFF",
        success="#34D399",
        warning="#FBBF24",
        danger="#F87171",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
    "pkgman": ResolvedTheme(
        name="pkgman",
        is_light=False,
        bg_primary="#090D16",
        bg_surface="#131B2E",
        bg_card="#18233B",
        bg_sidebar="#0D1321",
        bg_input="#0F172A",
        border="#24324D",
        border_strong="#3B4F7A",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#94A3B8",
        accent_primary="#8B5CF6",
        accent_secondary="#10B981",
        accent_gradient_start="#5B21B6",
        accent_gradient_end="#7C3AED",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#F87171",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
    "neuralstudio": ResolvedTheme(
        name="neuralstudio",
        is_light=False,
        bg_primary="#070C14",
        bg_surface="#0D1624",
        bg_card="#122033",
        bg_sidebar="#060A11",
        bg_input="#09101B",
        border="#1B304A",
        border_strong="#26476B",
        text_primary="#F8FAFC",
        text_secondary="#D6E4F0",
        text_muted="#8FA8C2",
        accent_primary="#22D3EE",
        accent_secondary="#10B981",
        accent_gradient_start="#0891B2",
        accent_gradient_end="#059669",
        button_text="#FFFFFF",
        success="#22C55E",
        warning="#F59E0B",
        danger="#F87171",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
    "obsidian-dark": ResolvedTheme(
        name="obsidian-dark",
        is_light=False,
        bg_primary="#09090B",
        bg_surface="#18181B",
        bg_card="#27272A",
        bg_sidebar="#111114",
        bg_input="#121215",
        border="#27272A",
        border_strong="#3F3F46",
        text_primary="#FAFAFA",
        text_secondary="#D4D4D8",
        text_muted="#A1A1AA",
        accent_primary="#60A5FA",
        accent_secondary="#818CF8",
        accent_gradient_start="#3B82F6",
        accent_gradient_end="#6366F1",
        button_text="#FFFFFF",
        success="#22C55E",
        warning="#F59E0B",
        danger="#EF4444",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
    "daylight-light": ResolvedTheme(
        name="daylight-light",
        is_light=True,
        bg_primary="#F1F5F9",
        bg_surface="#FFFFFF",
        bg_card="#F8FAFC",
        bg_sidebar="#E2E8F0",
        bg_input="#FFFFFF",
        border="#CBD5E1",
        border_strong="#94A3B8",
        text_primary="#0F172A",
        text_secondary="#334155",
        text_muted="#64748B",
        accent_primary="#2563EB",
        accent_secondary="#7C3AED",
        accent_gradient_start="#2563EB",
        accent_gradient_end="#7C3AED",
        button_text="#FFFFFF",
        success="#059669",
        warning="#D97706",
        danger="#DC2626",
        font_family="Segoe UI, Inter, Sans-Serif",
        corner_radius=12,
    ),
}


def resolve_theme(config: ThemeConfig | None = None) -> ResolvedTheme:
    """Resolve a ThemeConfig into concrete tokens by layering overrides onto a preset."""
    if config is None:
        return THEME_PRESETS["honeadevwrx"]

    base = THEME_PRESETS.get(config.preset, THEME_PRESETS["honeadevwrx"])
    return ResolvedTheme(
        name=base.name,
        is_light=base.is_light,
        bg_primary=config.bg_primary or base.bg_primary,
        bg_surface=config.bg_surface or base.bg_surface,
        bg_card=config.bg_card or base.bg_card,
        bg_sidebar=config.bg_sidebar or base.bg_sidebar,
        bg_input=base.bg_input if not config.bg_primary else config.bg_primary,
        border=config.border or base.border,
        border_strong=config.border_strong or base.border_strong,
        text_primary=config.text_primary or base.text_primary,
        text_secondary=config.text_secondary or base.text_secondary,
        text_muted=config.text_muted or base.text_muted,
        accent_primary=config.accent_primary or base.accent_primary,
        accent_secondary=config.accent_secondary or base.accent_secondary,
        accent_gradient_start=config.accent_gradient_start or config.accent_primary or base.accent_gradient_start,
        accent_gradient_end=config.accent_gradient_end or config.accent_secondary or base.accent_gradient_end,
        button_text=base.button_text,
        success=config.success or base.success,
        warning=config.warning or base.warning,
        danger=config.danger or base.danger,
        font_family=config.font_family or base.font_family,
        corner_radius=config.corner_radius if config.corner_radius is not None else base.corner_radius,
    )
