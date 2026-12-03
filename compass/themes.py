"""All application colors and design tokens; Qt handles logical-pixel DPI scaling."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette

SPACE = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24}
TYPE = {"small": 12, "body": 14, "heading": 24, "answer": 22}
COLORS = {
    "Dark": dict(
        bg="#0b1120",
        panel="#131c31",
        input="#0d1526",
        text="#eef3fc",
        muted="#9eb0cc",
        border="#2b3d5e",
        accent="#6fa8ff",
        accent_text="#071329",
        hover="#1d2d4d",
        answer="#111a2e",
        code="#091020",
        error="#ffd5c9",
        error_bg="#4c2320",
    ),
    "Light": dict(
        bg="#f3f6fc",
        panel="#ffffff",
        input="#f7f9fd",
        text="#0e1b33",
        muted="#51627d",
        border="#c5d2e8",
        accent="#0a3594",
        accent_text="#ffffff",
        hover="#e3ecfb",
        answer="#ffffff",
        code="#ebf1fa",
        error="#842810",
        error_bg="#ffede7",
    ),
    "High contrast": dict(
        bg="#000000",
        panel="#000000",
        input="#000000",
        text="#ffffff",
        muted="#ffffff",
        border="#ffffff",
        accent="#ffff00",
        accent_text="#000000",
        hover="#242424",
        answer="#000000",
        code="#000000",
        error="#ffffff",
        error_bg="#000000",
    ),
}


def resolved_theme(choice, app):
    if not hasattr(app, '_ally_style_hints'):
        app._ally_style_hints = app.styleHints()
        app._ally_accessibility = app._ally_style_hints.accessibility()
    if choice != "Follow Windows":
        return choice if choice in COLORS else "Dark"
    # Qt forwards native Windows contrast and color-scheme preferences.
    if app._ally_accessibility.contrastPreference().name == 'HighContrast':
        return "High contrast"
    return "Dark" if app._ally_style_hints.colorScheme() == Qt.ColorScheme.Dark else "Light"


def stylesheet(name="Dark", compact=False, family="Segoe UI"):
    c = COLORS[name]
    pad = 6 if compact else 10
    family = family.replace("'", "").replace('"', '')
    return f"""
QWidget {{ background: {c['bg']}; color: {c['text']}; font-family: '{family}'; font-size: 14px; }}
QLabel {{ background: transparent; }}
QLabel#brand {{ font-size: 24px; font-weight: 800; letter-spacing: 0.6px; }}
QLabel#heading {{ font-size: 24px; font-weight: 700; }}
QLabel#eyebrow {{ font-size: 11px; font-weight: 700; letter-spacing: 1px; color: {c['accent']}; }}
QLabel#muted, QLabel#interim {{ color: {c['muted']}; }}
QLabel#badge, QLabel#questionState {{ background: {c['hover']}; color: {c['text']}; padding: 6px 8px; border-radius: 6px; }}
QLabel#modePill {{ background: {c['hover']}; color: {c['accent']}; border: 1px solid {c['accent']}; padding: 4px 10px; border-radius: 12px; font-size: 12px; font-weight: 700; }}
QLabel#speakMeta {{ color: {c['muted']}; font-size: 12px; font-weight: 600; }}
QFrame#sidebar, QFrame#card, QWidget#statusStrip {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 10px; }}
QFrame#card QLabel {{ background: transparent; }}
QPushButton, QToolButton {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 7px; padding: {pad}px 12px; font-weight: 600; }}
QPushButton:hover, QToolButton:hover {{ background: {c['hover']}; }}
QPushButton:focus, QToolButton:focus, QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border: 2px solid {c['accent']}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {c['muted']}; }}
QPushButton#primary, QPushButton:checked {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; }}
QPushButton#primary:disabled, QPushButton#danger:disabled {{ background: {c['panel']}; color: {c['muted']}; border-color: {c['border']}; }}
QPushButton#danger {{ color: {c['error']}; background: {c['error_bg']}; border-color: {c['error']}; }}
QPushButton#chip {{ padding: 4px 10px; border-radius: 14px; font-size: 12px; font-weight: 600; }}
QPushButton#nav {{ text-align: left; border: 0; border-left: 3px solid transparent; border-radius: 6px; background: transparent; padding: {pad}px 10px; }}
QPushButton#nav:hover {{ background: {c['hover']}; }}
QPushButton#nav:checked {{ background: {c['hover']}; color: {c['text']}; border-left: 3px solid {c['accent']}; }}
QLineEdit, QComboBox, QSpinBox, QFontComboBox, QPlainTextEdit, QTextBrowser {{ background: {c['input']}; color: {c['text']}; border: 1px solid {c['border']}; border-radius: 7px; padding: {pad}px; selection-background-color: {c['accent']}; selection-color: {c['accent_text']}; }}
QComboBox QAbstractItemView {{ background: {c['panel']}; color: {c['text']}; selection-background-color: {c['hover']}; }}
QTextBrowser#answerCanvas {{ background: {c['answer']}; color: {c['text']}; border: 1px solid {c['border']}; padding: {pad}px; }}
QLabel#practiceQuestion {{ background: {c['panel']}; border: 1px solid {c['border']}; padding: 14px; border-radius: 10px; font-size: 22px; }}
QCheckBox {{ spacing: 8px; padding: 4px 0; }}
QProgressBar {{ background: {c['input']}; border: 1px solid {c['border']}; border-radius: 3px; max-height: 8px; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 2px; }}
QScrollArea {{ border: 0; }}
QSplitter::handle {{ background: {c['border']}; border-radius: 2px; }}
QTabWidget::pane {{ border: 1px solid {c['border']}; border-radius: 8px; background: {c['bg']}; padding: 6px; }}
QTabBar::tab {{ background: {c['panel']}; color: {c['muted']}; border: 1px solid {c['border']}; padding: 8px 14px; border-top-left-radius: 7px; border-top-right-radius: 7px; margin-right: 4px; font-weight: 600; }}
QTabBar::tab:selected {{ background: {c['hover']}; color: {c['text']}; border-bottom: 2px solid {c['accent']}; }}
QMenu, QMenuBar {{ background: {c['panel']}; color: {c['text']}; }}
QMenu::item:selected {{ background: {c['hover']}; }}
QToolTip {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; }}
QWidget#errorBanner {{ background: {c['error_bg']}; color: {c['error']}; border: 1px solid {c['error']}; border-radius: 6px; }}
QWidget#acesLoadingBadge {{ background: {c['hover']}; border: 1px solid {c['accent']}; border-radius: 14px; }}
"""


def document_style(name, size=22, family="Segoe UI"):
    c = COLORS[name]
    family = family.replace("'", "").replace('"', '')
    return f"body {{ color: {c['text']}; font-family: '{family}'; font-size: {size}px; }} p {{ margin: 8px 0 12px; }} h1,h2,h3 {{ color: {c['accent']}; margin: 12px 0 8px; }} li {{ margin: 6px 0; }} pre {{ background: {c['code']}; padding: 12px; white-space: pre-wrap; }} code,pre {{ font-family: Consolas, 'Cascadia Mono', monospace; }} a {{ color: {c['accent']}; }} .summary {{ font-size: {size + 4}px; font-weight: 600; }} table {{ border-collapse: collapse; width: 100%; margin: 8px 0; }} th, td {{ border: 1px solid {c['border']}; padding: 6px 8px; text-align: left; }}"


def apply_theme(app, choice, compact=False, family="Segoe UI"):
    name = resolved_theme(choice, app)
    c = COLORS[name]
    palette = QPalette()
    for role, key in ((QPalette.ColorRole.Window, 'bg'), (QPalette.ColorRole.Base, 'input'),
                      (QPalette.ColorRole.AlternateBase, 'panel'), (QPalette.ColorRole.Text, 'text'),
                      (QPalette.ColorRole.WindowText, 'text'), (QPalette.ColorRole.Button, 'panel'),
                      (QPalette.ColorRole.ButtonText, 'text'), (QPalette.ColorRole.Highlight, 'accent'),
                      (QPalette.ColorRole.HighlightedText, 'accent_text'), (QPalette.ColorRole.ToolTipBase, 'panel'),
                      (QPalette.ColorRole.ToolTipText, 'text'), (QPalette.ColorRole.Link, 'accent')):
        palette.setColor(role, QColor(c[key]))
    app.setPalette(palette)
    app.setFont(QFont(family, 10))
    app.setStyleSheet(stylesheet(name, compact, family))
    return name


# Overlay is intentionally dark regardless of the Standard view theme.
OVERLAY = dict(panel='#111622', raised='#192030', border='#2a354d', text='#edf2fc',
               muted='#9aa9c4', accent='#6fa8ff', success='#3ddc97', red='#c9252d',
               white='#ffffff', ink='#0b0f19', keyword='#c8a6ff', types='#72dccc',
               function='#9fc5ff', number='#ffcf89', comment='#9aa9c4')
ACCENTS = {'Aces Blue': '#6fa8ff', 'Periwinkle': '#8aa4ff', 'Mint': '#83dbbe', 'Lavender': '#c4a5ff', 'Sand': '#edc58b'}


def overlay_styles(accent='Aces Blue'):
    c = dict(OVERLAY, accent=ACCENTS.get(accent, OVERLAY['accent']))
    return f"""
QWidget#overlayRoot {{ background: {c['ink']}; color: {c['text']}; font-family: Inter, 'Segoe UI'; font-size: 13px; border: 1px solid rgba(111, 168, 255, 65); border-radius: 18px; }}
QWidget#overlayRoot QFrame#pillBar {{ background: rgba(15, 20, 32, 242); border: 1px solid rgba(255, 255, 255, 28); border-radius: 22px; }}
QWidget#overlayRoot QFrame#panel {{ background: rgba(15, 20, 32, 236); border: 1px solid rgba(255, 255, 255, 20); border-radius: 16px; }}
QWidget#overlayRoot QLabel {{ color: {c['text']}; background: transparent; border: 0; }}
QWidget#overlayRoot QLabel[muted="true"] {{ color: {c['muted']}; }}
QWidget#overlayRoot QLabel#stealthPill {{ background: rgba(61, 220, 151, 28); color: {c['success']}; border: 1px solid rgba(61, 220, 151, 90); border-radius: 10px; padding: 2px 8px; font-size: 11px; font-weight: 700; }}
QWidget#overlayRoot QLabel#stealthPill[ghost="true"] {{ background: rgba(111, 168, 255, 36); color: {c['accent']}; border: 1px solid {c['accent']}; }}
QWidget#overlayRoot QPushButton, QWidget#overlayRoot QComboBox, QWidget#overlayRoot QLineEdit {{ background: rgba(25, 32, 48, 235); color: {c['text']}; border: 1px solid rgba(255, 255, 255, 22); border-radius: 11px; padding: 3px 8px; min-height: 26px; font-weight: 600; font-size: 12px; }}
QWidget#overlayRoot QPushButton:hover {{ background: rgba(42, 54, 80, 245); border-color: rgba(255, 255, 255, 42); }}
QWidget#overlayRoot QPushButton:focus, QWidget#overlayRoot QLineEdit:focus, QWidget#overlayRoot QComboBox:focus {{ border: 2px solid {c['accent']}; }}
QWidget#overlayRoot QPushButton#primary, QWidget#overlayRoot QPushButton:checked, QWidget#overlayRoot QLabel#mark {{ background: {c['accent']}; color: {c['ink']}; border-color: {c['accent']}; border-radius: 11px; font-weight: 700; }}
QWidget#overlayRoot QPushButton#ghostBtn {{ background: rgba(255, 255, 255, 14); color: {c['muted']}; border: 1px solid rgba(255, 255, 255, 20); border-radius: 11px; padding: 3px 8px; font-size: 12px; }}
QWidget#overlayRoot QPushButton#ghostBtn:hover {{ color: {c['text']}; background: rgba(255, 255, 255, 26); }}
QWidget#overlayRoot QLabel#timer {{ background: rgba(201, 37, 45, 225); color: {c['white']}; padding: 4px 8px; border-radius: 10px; font-family: Consolas, monospace; font-size: 11px; font-weight: 700; min-width: 52px; }}
QWidget#overlayRoot QFrame#divider {{ background: rgba(255, 255, 255, 26); border: 0; }}
QWidget#overlayRoot QFrame#caret {{ background: {c['accent']}; border: 0; }}
QWidget#overlayRoot QTextBrowser {{ background: transparent; color: {c['text']}; border: 0; padding: 8px; }}
QWidget#overlayRoot QPushButton:disabled {{ color: {c['muted']}; }}
QWidget#overlayRoot QSlider::groove:horizontal {{ height: 4px; background: rgba(255, 255, 255, 28); border-radius: 2px; }}
QWidget#overlayRoot QSlider::handle:horizontal {{ width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; background: {c['accent']}; }}
"""
