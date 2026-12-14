from textual.app import App, ComposeResult
from textual.events import Key
from textual.widgets import Label


class KeyTesterApp(App):
    def compose(self) -> ComposeResult:
        yield Label(
            "===========================================\n"
            "NÄPPÄIMISTÖTESTAAJA\n"
            "===========================================\n\n"
            "Paina mitä tahansa näppäintä (esim. Ctrl+- tai Ctrl+Nuoli).\n"
            "Näet alapuolella, millä 'koodilla' Textual näkee sen.\n"
            "Ota tämä koodi ylös, niin sidotaan se kirjanpito-ohjelmaan!\n\n"
            "Paina q poistuaksesi.\n\n"
            "Odotetaan näppäintä...",
            id="output",
        )

    def on_key(self, event: Key) -> None:
        if event.key == "q":
            self.exit()

        lbl = self.query_one("#output", Label)
        lbl.update(
            "===========================================\n"
            "NÄPPÄIMISTÖTESTAAJA\n"
            "===========================================\n\n"
            f"Vastaanotettu tapahtuma:\n\n"
            f"Tekstikoodi (käytetään BINDINGS-listassa): [bold green]{event.key}[/bold green]\n"
            f"Kirjain: {event.character}\n"
            f"Tulostettava: {event.is_printable}\n\n"
            "Paina q poistuaksesi."
        )


if __name__ == "__main__":
    app = KeyTesterApp()
    app.run()
