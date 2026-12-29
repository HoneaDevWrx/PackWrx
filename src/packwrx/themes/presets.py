"""Brand theme presets and token resolution for PackWrx installers."""

from __future__ import annotations

from dataclasses import dataclass

from packwrx.schema.manifest import ThemeConfig

_DEFAULT_FONT = "Segoe UI Variable Text, Segoe UI, Inter, Sans-Serif"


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
    accent_hover: str
    accent_subtle: str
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
        bg_primary="#0D1117",
        bg_surface="#131922",
        bg_card="#18202C",
        bg_sidebar="#090C11",
        bg_input="#0A0E14",
        border="#212B3A",
        border_strong="#314056",
        text_primary="#F1F5F9",
        text_secondary="#CBD5E1",
        text_muted="#8A99AE",
        accent_primary="#2563EB",
        accent_secondary="#38BDF8",
        accent_hover="#3B82F6",
        accent_subtle="#16233B",
        accent_gradient_start="#2563EB",
        accent_gradient_end="#2563EB",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#EF4444",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
    "vibegalaxy": ResolvedTheme(
        name="vibegalaxy",
        is_light=False,
        bg_primary="#0B101B",
        bg_surface="#111829",
        bg_card="#162036",
        bg_sidebar="#080C15",
        bg_input="#090E18",
        border="#1E2B42",
        border_strong="#2E4163",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#8B9CB4",
        accent_primary="#0284C7",
        accent_secondary="#818CF8",
        accent_hover="#0EA5E9",
        accent_subtle="#12233F",
        accent_gradient_start="#0284C7",
        accent_gradient_end="#0284C7",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#EF4444",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
    "vibegalaxy-cli": ResolvedTheme(
        name="vibegalaxy-cli",
        is_light=False,
        bg_primary="#0A0D16",
        bg_surface="#111626",
        bg_card="#171D32",
        bg_sidebar="#070910",
        bg_input="#080B13",
        border="#222A42",
        border_strong="#344064",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#909CB8",
        accent_primary="#7C3AED",
        accent_secondary="#38BDF8",
        accent_hover="#8B5CF6",
        accent_subtle="#1E1842",
        accent_gradient_start="#7C3AED",
        accent_gradient_end="#7C3AED",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#EF4444",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
    "cmakevis": ResolvedTheme(
        name="cmakevis",
        is_light=False,
        bg_primary="#0B1220",
        bg_surface="#111A2E",
        bg_card="#16223A",
        bg_sidebar="#080E19",
        bg_input="#09101C",
        border="#22314B",
        border_strong="#32476A",
        text_primary="#F1F5F9",
        text_secondary="#CBD5E1",
        text_muted="#8CA0BA",
        accent_primary="#0284C7",
        accent_secondary="#34D399",
        accent_hover="#0EA5E9",
        accent_subtle="#10243C",
        accent_gradient_start="#0284C7",
        accent_gradient_end="#0284C7",
        button_text="#FFFFFF",
        success="#34D399",
        warning="#F59E0B",
        danger="#EF4444",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
    "pkgman": ResolvedTheme(
        name="pkgman",
        is_light=False,
        bg_primary="#090D16",
        bg_surface="#12192B",
        bg_card="#172036",
        bg_sidebar="#0C111E",
        bg_input="#0A0F1A",
        border="#232E47",
        border_strong="#344468",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#8D9BB5",
        accent_primary="#6D28D9",
        accent_secondary="#10B981",
        accent_hover="#7C3AED",
        accent_subtle="#1D173C",
        accent_gradient_start="#6D28D9",
        accent_gradient_end="#6D28D9",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#EF4444",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
    "neuralstudio": ResolvedTheme(
        name="neuralstudio",
        is_light=False,
        bg_primary="#0A0F14",
        bg_surface="#101822",
        bg_card="#15202D",
        bg_sidebar="#070B0F",
        bg_input="#080D12",
        border="#1E2E3E",
        border_strong="#2C4359",
        text_primary="#F1F5F9",
        text_secondary="#C9D8E6",
        text_muted="#859BB0",
        accent_primary="#0891B2",
        accent_secondary="#10B981",
        accent_hover="#06B6D4",
        accent_subtle="#0D2530",
        accent_gradient_start="#0891B2",
        accent_gradient_end="#0891B2",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#EF4444",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
    "obsidian-dark": ResolvedTheme(
        name="obsidian-dark",
        is_light=False,
        bg_primary="#09090B",
        bg_surface="#141418",
        bg_card="#1C1C22",
        bg_sidebar="#0E0E11",
        bg_input="#101014",
        border="#27272A",
        border_strong="#3F3F46",
        text_primary="#FAFAFA",
        text_secondary="#D4D4D8",
        text_muted="#9CA3AF",
        accent_primary="#2563EB",
        accent_secondary="#60A5FA",
        accent_hover="#3B82F6",
        accent_subtle="#172038",
        accent_gradient_start="#2563EB",
        accent_gradient_end="#2563EB",
        button_text="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#EF4444",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
    "daylight-light": ResolvedTheme(
        name="daylight-light",
        is_light=True,
        bg_primary="#F8FAFC",
        bg_surface="#FFFFFF",
        bg_card="#F1F5F9",
        bg_sidebar="#F1F5F9",
        bg_input="#FFFFFF",
        border="#CBD5E1",
        border_strong="#94A3B8",
        text_primary="#0F172A",
        text_secondary="#334155",
        text_muted="#64748B",
        accent_primary="#2563EB",
        accent_secondary="#0284C7",
        accent_hover="#1D4ED8",
        accent_subtle="#DBEAFE",
        accent_gradient_start="#2563EB",
        accent_gradient_end="#2563EB",
        button_text="#FFFFFF",
        success="#059669",
        warning="#D97706",
        danger="#DC2626",
        font_family=_DEFAULT_FONT,
        corner_radius=8,
    ),
}


def resolve_theme(config: ThemeConfig | None = None) -> ResolvedTheme:
    """Resolve a ThemeConfig into concrete tokens by layering overrides onto a preset."""
    if config is None:
        return THEME_PRESETS["honeadevwrx"]

    base = THEME_PRESETS.get(config.preset, THEME_PRESETS["honeadevwrx"])
    accent_primary = config.accent_primary or base.accent_primary
    accent_hover = base.accent_hover if not config.accent_primary else config.accent_primary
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
        accent_primary=accent_primary,
        accent_secondary=config.accent_secondary or base.accent_secondary,
        accent_hover=accent_hover,
        accent_subtle=base.accent_subtle,
        accent_gradient_start=config.accent_gradient_start or accent_primary or base.accent_gradient_start,
        accent_gradient_end=config.accent_gradient_end or accent_primary or base.accent_gradient_end,
        button_text=base.button_text,
        success=config.success or base.success,
        warning=config.warning or base.warning,
        danger=config.danger or base.danger,
        font_family=config.font_family or base.font_family,
        corner_radius=config.corner_radius if config.corner_radius is not None else base.corner_radius,
    )
