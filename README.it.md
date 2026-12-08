# orca-telegram-bridge

*English: [README.md](README.md)*

Parla con un bot di Orca da Telegram. Mandi un messaggio al tuo bot Telegram, il ponte lo
inoltra a un bot dentro Orca e la risposta torna su Telegram. Vocali, foto e video arrivano
al bot come file, senza trascrizione.

Il ponte è un solo pacchetto Python, solo libreria standard, che gira come servizio utente.

## Cosa fa

- Chiede i messaggi nuovi a Telegram con long polling. Nessuna porta aperta, nessun webhook.
- Risponde solo nella chat privata dell'account che ammetti. Gruppi, canali e altri account
  vengono ignorati, anche se il bot viene aggiunto a un gruppo.
- Inoltra testo, vocali, file audio, foto, video e videomessaggi. Accetta anche immagini,
  audio e video mandati come file.
- Scarica gli allegati nella cartella di stato e dà al bot il loro percorso. I file più
  vecchi di sette giorni vengono cancellati.
- Aspetta la risposta mostrando "sta scrivendo", smette di aspettare dopo dieci minuti e
  te lo dice; una risposta che arriva più tardi viene inoltrata comunque (entro 24 ore).
- Spezza le risposte lunghe sotto il limite di Telegram.
- Tiene i log senza il contenuto dei messaggi e senza il token.

## Requisiti

- Linux con sessione utente systemd (`systemctl --user`).
- Python 3.10 o successivo.
- Orca installato, con un bot che possa ricevere domande di orchestrazione.
- Un token di bot Telegram da [@BotFather](https://t.me/BotFather).

## Installazione

L'unità di esempio si aspetta il progetto in `~/orca-telegram-bridge`. Se lo metti altrove,
cambia `WorkingDirectory` in `deploy/orca-telegram-bridge.service`.

```sh
git clone https://github.com/matteopasseri407/orca-telegram-bridge.git ~/orca-telegram-bridge
cd ~/orca-telegram-bridge

# Obbligatorio: aggiungi la cartella a Orca come progetto. Il ponte apre lì il suo
# terminale casella; senza, Orca risponde selector_not_found.
orca repo add --path ~/orca-telegram-bridge --kind git

# Facoltativo: controlla che i test passino.
python3 -m unittest discover -s tests

# Obbligatorio: il nome del bot di Orca a cui parlare.
mkdir -p ~/.config/orca-telegram-bridge
cat > ~/.config/orca-telegram-bridge/config.env <<'EOF'
export ORCA_TELEGRAM_BRIDGE_BOT='my-bot'
EOF
chmod 600 ~/.config/orca-telegram-bridge/config.env

# Obbligatorio: il token Telegram, in un file env suo.
(umask 077; printf "export TELEGRAM_BOT_TOKEN='123456:ABC-DEF...'\n" \
  > ~/.config/orca-telegram-bridge/secrets.env)

# Il servizio utente.
mkdir -p ~/.config/systemd/user
cp deploy/orca-telegram-bridge.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now orca-telegram-bridge.service
systemctl --user status orca-telegram-bridge.service
```

Il ponte parte anche senza token e aspetta. Prende il token appena il file dei segreti
compare, senza riavvio. Per lasciare il servizio acceso quando non hai una sessione aperta,
abilita una volta il lingering: `loginctl enable-linger "$USER"`.

## Ammettere il proprio account

Il ponte non si fida del primo account che gli scrive: chiunque trovi il bot potrebbe
essere quello. Annota il mittente e aspetta che scelga tu.

1. Manda un messaggio qualsiasi al bot dall'account Telegram che vuoi usare.
2. Leggi il mittente annotato:

   ```sh
   grep 'from.id=' ~/.local/state/orca-telegram-bridge/bridge.log
   ```

   La riga ha l'id numerico, il nome utente e `chat=private`. Controlla che nome utente e
   ora siano i tuoi.

3. Scrivi l'id numerico nel file dell'account ammesso:

   ```sh
   mkdir -p ~/.config/orca-telegram-bridge
   (umask 077; echo IL_TUO_ID_NUMERICO > ~/.config/orca-telegram-bridge/allowed_id)
   ```

Il ponte adotta il file senza riavvio. Per cambiare account riscrivi lo stesso file. Per
scollegare, cancellalo. Se il file dei segreti contiene `ORCA_TELEGRAM_BRIDGE_ALLOWED_ID`,
vale quel valore al posto del file; l'id sta in un file a parte perché non è un segreto.

## Configurazione

I valori si leggono dalle variabili d'ambiente `ORCA_TELEGRAM_BRIDGE_*` e, per quelle non
impostate, da `~/.config/orca-telegram-bridge/config.env`. Il file usa righe
`export NOME='valore'`, come un file env di shell, e deve essere tuo e non scrivibile da
gruppo o da altri.

| Variabile | Predefinito | Significato |
|---|---|---|
| `ORCA_TELEGRAM_BRIDGE_BOT` | obbligatoria | nome del bot Orca; i messaggi vanno a `bot:<nome>` |
| `ORCA_TELEGRAM_BRIDGE_SECRETS_FILE` | `~/.config/orca-telegram-bridge/secrets.env` | file env col token |
| `ORCA_TELEGRAM_BRIDGE_TOKEN_NAME` | `TELEGRAM_BOT_TOKEN` | nome della chiave nel file dei segreti |
| `ORCA_TELEGRAM_BRIDGE_ALLOWED_ID_FILE` | `~/.config/orca-telegram-bridge/allowed_id` | file con l'id numerico ammesso |
| `ORCA_TELEGRAM_BRIDGE_LANGUAGE` | `en` | lingua dei messaggi del ponte: `en` o `it` |
| `ORCA_TELEGRAM_BRIDGE_ORCA` | `orca` | eseguibile di Orca |
| `ORCA_TELEGRAM_BRIDGE_STATE_DIR` | `~/.local/state/orca-telegram-bridge` | stato, log e file scaricati |
| `ORCA_TELEGRAM_BRIDGE_WORKTREE` | radice del progetto | cartella che Orca usa per il terminale-casella |
| `ORCA_TELEGRAM_BRIDGE_ORCA_CHAT` | vuota | id della chat Orca; vuota vuol dire la Home Chat del bot |
| `ORCA_TELEGRAM_BRIDGE_CONFIG_FILE` | `~/.config/orca-telegram-bridge/config.env` | percorso del file di configurazione |
| `ORCA_TELEGRAM_BRIDGE_API` | `https://api.telegram.org` | base delle API Telegram, per le prove |

Servizio e log:

| Cosa | Comando |
|---|---|
| Stato | `systemctl --user status orca-telegram-bridge.service` |
| Riavvio | `systemctl --user restart orca-telegram-bridge.service` |
| Spegnere | `systemctl --user disable --now orca-telegram-bridge.service` |
| Log del ponte | `~/.local/state/orca-telegram-bridge/bridge.log` |
| Log di systemd | `journalctl --user -u orca-telegram-bridge.service` |

Il log contiene tipi, lunghezze, tempi e id tecnici; mai testi dei messaggi, mai il token.
Il riavvio serve solo dopo una modifica al codice.

## Sicurezza

- Solo long polling: il ponte non apre porte e non registra webhook.
- Risponde solo nella chat privata dell'account ammesso. Tutto il resto viene ignorato in
  silenzio, e il mittente di un messaggio privato viene annotato solo finché non c'è un
  account ammesso: il primo che scrive non viene mai ammesso da solo.
- Il token resta nel file dei segreti e in memoria. Non finisce mai nei log, non viene mai
  stampato e non entra nell'ambiente dei processi figli.
- I file di configurazione, dei segreti e dell'id si usano solo se sono tuoi e non
  scrivibili da gruppo o da altri. Un file di configurazione con permessi sbagliati ferma
  il ponte; un file dei segreti con permessi sbagliati vale come assente.
- Il ponte gira come il tuo utente e imposta `umask 077`; i file scaricati sono `0600`.
- Le chat di Telegram con i bot non sono cifrate da un capo all'altro: i messaggi passano
  dai server di Telegram.

## Limiti

- Un messaggio alla volta: mentre il bot lavora, i successivi aspettano.
- Un solo lettore per bot Telegram. Un webhook attivo o un altro programma che chiama
  `getUpdates` fa rispondere Telegram con `HTTP 409`, che il ponte annota nel log. Il ponte
  non cancella i webhook.
- Telegram lascia scaricare ai bot file fino a 20 MB.
- Nessuna trascrizione: vocali, audio, immagini e video arrivano al bot come file.
- GIF, sticker, posizione, contatti e documenti che non siano immagini, audio o video non
  vengono inoltrati.
- Ogni elemento di un album di foto arriva come messaggio separato.
- Le risposte sono testo semplice: il bot non può mandare file, immagini o vocali.
- Se il ponte si ferma mentre un messaggio è in lavorazione, quel messaggio non viene
  ripetuto, per non farlo eseguire due volte.
- Se Orca si riavvia o il terminale-casella viene chiuso, le risposte in arrivo non
  raggiungono Telegram: restano nella chat del bot.
- La cartella di lavoro di Orca deve restare registrata in Orca.

## Uso con NeXgen

NeXgen tiene i segreti dell'host in `~/.config/nexgen/secrets.env`, nello stesso formato
`export NOME='valore'`. Se il token Telegram è già lì, punta il ponte a quel file invece di
copiare il token:

```sh
export ORCA_TELEGRAM_BRIDGE_SECRETS_FILE='~/.config/nexgen/secrets.env'
export ORCA_TELEGRAM_BRIDGE_TOKEN_NAME='TELEGRAM_BOT_TOKEN'
```

Metti queste righe in `~/.config/orca-telegram-bridge/config.env`. Tieni il token in un
posto solo.

## Come parla con Orca

Il ponte usa i comandi pubblici della CLI di Orca, attraverso un terminale che crea come
propria casella di posta. I dettagli sono in [docs/orca-protocol.md](docs/orca-protocol.md).

## Licenza

MIT, vedi [LICENSE](LICENSE).
