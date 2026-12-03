"""Render synthetic ACES Ally UI examples offscreen. No API calls or private context."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
from PySide6.QtWidgets import QApplication
from compass import ui
from compass.logo import AcesSplashScreen


def main():
    output = Path(__file__).resolve().parents[1] / 'docs/screenshots'
    output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    ui.MainWindow.refresh_devices = lambda _: None

    # Render branded startup splash screen
    splash = AcesSplashScreen(reduced_motion=True)
    splash.set_progress(88, 'Loading ACES Ally · Aces Intelligence')
    splash.show()
    for _ in range(4):
        app.processEvents()
    splash.grab().save(str(output / 'splash.png'))
    splash.complete()

    with tempfile.TemporaryDirectory() as preferences:
        os.environ['LOCALAPPDATA'] = preferences
        window = ui.MainWindow(app)
        window.resize(1440, 1100)
        window.show(); window.go(2); window.set_preset('Side by side')
        window.transcript_view.appendPlainText('[14:32:08] How would you test a new API?')
        window.transcript_view.finish_turn('How would you test a new API?')
        window.transcript_view.appendPlainText('[14:33:12] How would you investigate intermittent failures?')
        window.transcript_view.finish_turn('How would you investigate intermittent failures?')
        window.question.setPlainText('How would you investigate intermittent failures?')
        window.question_state.setText('Latest detected question · edit before answering')
        workspace = window.answer_workspace
        workspace.begin(1, 'How would you test a new API?', 0)
        workspace.update_answer(1, 'I would cover expected behavior, edge cases, and failure responses.', 'done')
        workspace.begin(2, 'How would you investigate intermittent failures?', 1)
        workspace.update_answer(2, 'I would **reproduce the failure**, isolate the conditions, and verify the fix.\n\n## Key points\n- Capture **logs and request IDs**.\n- Compare passing and failing inputs.\n- Add a regression check.\n\n## Example check\n```python\nassert response.status_code == 200\nassert "result" in response.json()\n```\n\n## Resume evidence / confirm\nConfirm the tools and project examples you have used.', 'done')
        workspace.latest(); window.status_strip.set_answer('done')
        window.footer.setText('Synthetic demo · ACES Ally · no API keys or private documents · no network calls')
        for theme, filename in [('Dark', 'dark.png'), ('Light', 'light.png'), ('High contrast', 'high-contrast.png')]:
            window.theme_choice.setCurrentText(theme)
            for _ in range(4): app.processEvents()
            workspace.browser.verticalScrollBar().setValue(0)
            window.grab().save(str(output / filename))

        # Setup / Subscription Mode screenshot (ChatGPT Plus/Pro view)
        window.theme_choice.setCurrentText('Dark')
        window.set_provider_mode('chatgpt_subscription')
        window.go(0)
        for _ in range(4): app.processEvents()
        window.grab().save(str(output / 'setup-subscription.png'))

        # Partnership Meeting Hub screenshot
        window.theme_choice.setCurrentText('Dark')
        window.partnership.partner_name.setText('Northstar Cloud Systems')
        window.partnership.partner_brief.setPlainText('Enterprise cloud integrator serving 40+ mid-market organizations seeking real-time AI workflow copilots.')
        window.partnership.commitment_input.setText('Share API sandbox access & security overview by Friday')
        window.partnership.add_commitment()
        window.go(5)
        for _ in range(4): app.processEvents()
        window.grab().save(str(output / 'partnership.png'))

        window.go(4)
        window.settings_search.setText('appearance')
        for _ in range(3): app.processEvents()
        window.grab().save(str(output / 'settings.png'))

        # Ghostly-inspired Stealth Overlay HUD screenshot
        window.set_shell('Overlay')
        window.resize(860, 560)
        window.mic_devices.addItem('Microphone: USB Studio Mic [default]', {'index': 9, 'name': 'USB Studio Mic', 'rate': 48000, 'channels': 1, 'loopback': False, 'default': True})
        window.mic_devices.setCurrentIndex(1)
        window.meter.setValue(68)
        window.mic_level_value = 44
        window.overlay.sync()
        for _ in range(4): app.processEvents()
        window.grab().save(str(output / 'overlay-stealth.png'))
        window.set_shell('Standard')

        window.go(2); window.mini_action.setChecked(True)
        for _ in range(3): app.processEvents()
        window.mini_browser.verticalScrollBar().setValue(0)
        window.grab().save(str(output / 'mini-bar.png'))
        window.mini_action.setChecked(False)
        window.closed = True; window.close(); app.processEvents()


if __name__ == '__main__':
    main()
