![Streams AIO · Stack sanitizzato](docs/images/streams-aio-banner.svg)

<div align="center">

[Recovery GUI](https://github.com/dav1dera/streams-aio-recovery-gui) · **Stack sanitizzato** · [Backup DR](https://github.com/dav1dera/streams-aio-dr) (privato)

[![Sincronizzazione](https://github.com/dav1dera/streams-aio-sanitized/actions/workflows/public-sync-tests.yml/badge.svg?branch=main)](https://github.com/dav1dera/streams-aio-sanitized/actions/workflows/public-sync-tests.yml) [![Compatibilità del recupero](https://github.com/dav1dera/streams-aio-sanitized/actions/workflows/recovery-compatibility.yml/badge.svg?branch=main)](https://github.com/dav1dera/streams-aio-sanitized/actions/workflows/recovery-compatibility.yml)

</div>

La VM dello stack invia qui **Docker Compose, configurazioni pubbliche e versioni delle immagini**. Infisical custodisce i segreti. La Recovery GUI combina le due parti quando ripristini le VM.

[Modificare lo stack](#modifiche-quotidiane) · [Controllare GitHub](#controllare-github) · [Installare il servizio](#attivare-la-sincronizzazione) · [Ripristinare](#ripristinare-su-un-nuovo-host)

> [!IMPORTANT]
> **Hai perso le VM?** Apri la [guida al ripristino](#ripristinare-su-un-nuovo-host). Ti servono il backup privato, il commit associato e una chiave age compatibile. Clonare questo repository da solo lascia fuori i dati privati.

## Come funziona

| Cosa cambia | Dove arriva e quando |
| --- | --- |
| Compose, file pubblici e immagini in uso | Qui su GitHub, ogni **15 minuti** circa e solo se ci sono differenze. |
| Password, token e URL con credenziali | Da Infisical ai file privati della VM, quando l’Agent rileva la modifica. |
| Dati necessari al recupero | In una [release privata](https://github.com/dav1dera/streams-aio-dr/releases) cifrata con age, ogni giorno alle **04:30** circa. |

La sincronizzazione va **dalla VM a GitHub**. Applica prima la modifica sulla VM. Il servizio di sincronizzazione legge le immagini effettive, controlla il contenuto, pubblica su `main` e verifica i file rileggendoli da GitHub. Un commit fatto dal browser non aggiorna i container.

<details>
<summary><strong>Vedi i tre percorsi e cosa include il backup</strong></summary>

![Dalla VM a GitHub, da Infisical ai servizi e dai servizi al backup cifrato](docs/images/local-to-github.svg)

Il primo controllo pubblico avviene circa cinque minuti dopo l’avvio. Le esecuzioni successive hanno un ritardo casuale fino a un minuto.

Il coordinatore DR sincronizza prima la parte pubblica e registra nel backup il commit verificato. Conserva il database e la configurazione di Infisical, i file dell’Agent, il database di Nginx Proxy Manager (NPM) e gli snapshot SQLite di AIOStreams e AIOMetadata. Per le risorse con regola `stopped_archive` aggiunge `services-state.tar.gz.age`. La cattura di quei dati può fermare brevemente i container che li scrivono.

Il timer privato segue il fuso della VM, `Europe/Rome` nell’installazione di riferimento, con un ritardo casuale fino a dieci minuti. Recupera gli avvii persi. La rotazione conserva al massimo **cinque release verificate**, comprese quelle manuali. Una modifica a Infisical o a un profilo AIO entra nel prossimo backup riuscito.

</details>

## Modifiche quotidiane

| Vuoi cambiare… | Intervieni qui |
| --- | --- |
| Porte, IP, reti o dipendenze | [docker-compose.yml](docker-compose.yml) sulla VM |
| Un’impostazione come TTL o numero di processi | `data/<servizio>/.env` |
| Un file pubblico YAML, JSON, TOML o CONF | `data/<servizio>/public/`, `config/public/` o `config/templates/` |
| Una password o un token | GUI Infisical, nella cartella del servizio |
| Un file con campi sia pubblici sia privati | [Piano di recupero](config/dr-render-plan.json) e [associazioni Infisical](config/private-config-overlays.json) |

> [!WARNING]
> Tieni i segreti fuori dai file pubblici, anche nei commenti. I controlli possono bloccare una pubblicazione sospetta, ma non riconoscono ogni possibile credenziale. Evita `git add .` nello stack attivo.

### Applicare una modifica a Comet

Dopo aver salvato l’ENV pubblico o atteso l’aggiornamento del file privato da parte dell’Agent, esegui sulla VM dello stack. Il comando verifica Compose senza stampare i valori e ricrea soltanto Comet. Prevedi una breve interruzione del servizio.

```bash
cd /home/pi/streams-aio &&
test -s .secrets/comet.env &&
docker compose --profile all config --quiet &&
docker compose --profile all up -d --no-deps --force-recreate comet &&
docker compose --profile all ps comet
```

Per una modifica pubblica puoi aspettare il timer. **Hai cambiato segreti, profili AIO o collegamenti dell’Agent?** [Crea un nuovo backup](#controllare-ed-eseguire-i-processi) per salvarli subito.

### Aggiungere un servizio

Nella [Recovery GUI](https://github.com/dav1dera/streams-aio-recovery-gui) scegli **Aggiungi servizio → Stack esistente** se la VM ha già Agent, sincronizzazione pubblica e backup DR attivi. Puoi aggiungere il servizio senza ricaricare un vecchio backup. Il **Collaudo locale** su VM di prova esclude GitHub e backup.

<details>
<summary><strong>Procedura manuale e struttura delle cartelle</strong></summary>

1. Prepara la cartella del servizio e le impostazioni pubbliche. Lascia a Infisical le credenziali, inclusi gli indirizzi di database che contengono una password.
2. Configura l’Agent per leggere i segreti della cartella e generare il file privato. Verifica che la sua identità possa leggere la cartella in Infisical.
3. In Compose indica l’immagine, le reti, i montaggi, le dipendenze e il controllo di salute. Elenca il file pubblico prima del privato.
4. Decidi quali dati ripartono vuoti. Per quelli da salvare dichiara [le risorse](config/service-resources.json) e verifica il produttore di backup. Per un nuovo database condiviso prevedi la creazione di database, utente e permessi durante il recupero.
5. Convalida Compose, avvia il nuovo servizio e controlla che risponda. Verifica poi il commit pubblico e una nuova release privata associata.

```text
streams-aio/
├── docker-compose.yml
├── data/nuovo-servizio/
│   ├── .env                  impostazioni pubbliche
│   ├── public/               configurazioni pubbliche
│   └── data/                 dati esclusi dalla pubblicazione
└── .secrets/
    └── nuovo-servizio.env    generato dall’Agent
```

```yaml
env_file:
  - ./data/nuovo-servizio/.env
  - ./.secrets/nuovo-servizio.env
```

L’ultimo file prevale in caso di chiavi duplicate. Le voci in `environment` hanno precedenza su entrambi i file. Per un file misto nuovo servono un modello, la destinazione e l’associazione esplicita di ogni campo privato.

[Comet in sette passaggi](docs/ESEMPI-PRATICI.md#aggiungere-comet-da-zero) · [Rimozione di un servizio](docs/ESEMPI-PRATICI.md#rimuovere-un-servizio) · [File e volumi nella GUI](https://github.com/dav1dera/streams-aio-recovery-gui/blob/main/docs/SERVICE-RESOURCES.md) · [Precedenza degli ENV](https://docs.docker.com/reference/compose-file/services/#env_file)

</details>

<details>
<summary><strong>Quali file restano fuori da GitHub?</strong></summary>

Il servizio seleziona i file in base al percorso, al formato, ai riferimenti Infisical e ai controlli sul contenuto. Può pubblicare anche `.env.example`, script e documenti ammessi. Per le cartelle dati registra i percorsi e i permessi necessari a ricrearle.

Restano privati `.env` alla radice, `.secrets/`, `.generated/`, database, cache, log, archivi, certificati e chiavi. Le regole di `.gitignore` possono escludere altri file. **Un file escluso dalla pubblicazione ha una copia di sicurezza solo se il backup lo include esplicitamente.**

Le configurazioni gestite dalle applicazioni vengono inizializzate al recupero. L’Agent aggiorna le destinazioni private configurate. Le impostazioni ordinarie restano modificabili nei file dei servizi.

</details>

## Controllare GitHub

Controlla prima i [commit di main](https://github.com/dav1dera/streams-aio-sanitized/commits/main/). Per un ripristino cerca **il commit indicato dalla release DR**, che può essere precedente all’ultimo commit pubblico.

- [Public stack sync safety](https://github.com/dav1dera/streams-aio-sanitized/actions/workflows/public-sync-tests.yml) verifica le regole di pubblicazione e preparazione.
- [Recovery compatibility](https://github.com/dav1dera/streams-aio-sanitized/actions/workflows/recovery-compatibility.yml) verifica immagini Linux amd64, PostgreSQL, dipendenze, reti, ordine di avvio, file e riferimenti privati. Legge la versione di NPM dall’immagine prevista e prova gli script con dati simulati.

Il secondo controllo usa la GUI **dev.13** come riferimento fisso. Parte a ogni aggiornamento di `main`, nelle pull request e ogni giorno alle **06:17 UTC**. Per avviarlo a mano scegli **Run workflow**.

| Esito | Azione |
| --- | --- |
| Verde | Il controllo è riuscito. Completa la prova su VM con credenziali reali e addon Stremio. |
| `INCOMPATIBLE` | Controlla la versione, la piattaforma o la dipendenza segnalata. |
| `UNAVAILABLE` | La verifica è incompleta. Controlla il registro dell’immagine e riprova. |

I test su GitHub non intervengono sulle VM e lasciano proseguire la rotazione dei backup. Se manca un commit atteso, controlla il servizio **sulla VM**.

### Controllare ed eseguire i processi

```bash
systemctl list-timers streams-aio-public-sync.timer streams-aio-dr.timer --no-pager
systemctl show streams-aio-public-sync.service streams-aio-dr.service \
  -p Id -p Result -p ExecMainStatus -p ExecMainExitTimestamp
```

Cerca `Result=success` ed `ExecMainStatus=0`. Tra due esecuzioni lo stato `inactive` è normale per questi servizi. Verifica la data dell’ultimo esito e il prossimo avvio.

<details>
<summary><strong>Controllare senza pubblicare, sincronizzare subito o creare un backup</strong></summary>

**Controlla senza pubblicare.** Il programma confronta la VM con il ramo `main` di GitHub.

```bash
SYNC_HOME=/home/pi/.local/share/streams-aio-public-sync
"$SYNC_HOME/venv/bin/python" -B "$SYNC_HOME/tooling/scripts/sync-public-stack.py" \
  --source /home/pi/streams-aio --seamless
```

Attendi `PUBLIC_SYNC_CHECK PASS`. Con `changed_files=0` non serve un nuovo commit. Se la verifica fallisce, la pubblicazione si ferma. Usa il codice e il percorso nella [guida agli errori](docs/ESEMPI-PRATICI.md#diagnosticare-un-blocco), evitando di condividere file privati.

**Pubblica solo la configurazione ammessa.**

```bash
sudo systemctl start streams-aio-public-sync.service
```

**Crea un backup cifrato.** Il coordinatore richiama anche la sincronizzazione pubblica. Verifica poi la nuova release privata e il commit indicato nel manifest.

```bash
sudo systemctl start streams-aio-dr.service
```

</details>

## Attivare la sincronizzazione

I comandi si riferiscono all’utente `pi` e allo stack in `/home/pi/streams-aio`. Per una nuova installazione personale segui prima la [guida alla configurazione delle due VM](https://github.com/dav1dera/streams-aio-recovery-gui/blob/main/docs/SETUP-DA-ZERO.md). Il programma e le unità includono riferimenti specifici a utente, percorsi e repository.

Servono Docker e Compose accessibili all’utente del servizio, Agent configurato, Python 3.11 o successivo, Git e GitHub CLI con accesso in scrittura a questo repository. Il [coordinatore del backup privato](https://github.com/dav1dera/streams-aio-dr#install-on-docker-stack) si installa separatamente.

<details>
<summary><strong>Prima installazione sulla VM dello stack</strong></summary>

**1. Prepara una copia separata degli strumenti** come utente `pi`. La cartella `tooling` deve essere nuova. Se GitHub CLI è già autenticata con l’account corretto puoi saltare il login.

```bash
SYNC_HOME=/home/pi/.local/share/streams-aio-public-sync
sudo apt-get install -y git gh python3-venv &&
mkdir -p "$SYNC_HOME" &&
git clone --depth 1 https://github.com/dav1dera/streams-aio-sanitized.git "$SYNC_HOME/tooling" &&
python3 -m venv "$SYNC_HOME/venv" &&
"$SYNC_HOME/venv/bin/python" -m pip install -r "$SYNC_HOME/tooling/scripts/requirements-public-sync.txt"
```

```bash
gh auth login --hostname github.com
```

**2. Controlla la configurazione** nella stessa sessione. Prosegui soltanto con `PUBLIC_SYNC_CHECK PASS`.

```bash
"$SYNC_HOME/venv/bin/python" -B "$SYNC_HOME/tooling/scripts/sync-public-stack.py" \
  --source /home/pi/streams-aio --seamless
```

**3. Installa le regole e il timer.** L’ultima riga avvia una pubblicazione reale. Cerca `SYSTEMD_PUBLIC_SYNC_RUN PASS` e `SYSTEMD_PUBLIC_SYNC_TIMER PASS`.

```bash
"$SYNC_HOME/venv/bin/python" -B "$SYNC_HOME/tooling/scripts/install-public-sync-policy.py" \
  --source /home/pi/streams-aio &&
sudo install -m 644 "$SYNC_HOME/tooling/systemd/streams-aio-public-sync.service" /etc/systemd/system/ &&
sudo install -m 644 "$SYNC_HOME/tooling/systemd/streams-aio-public-sync.timer" /etc/systemd/system/ &&
sudo systemctl daemon-reload &&
sudo systemctl enable --now streams-aio-public-sync.timer &&
sudo -v &&
"$SYNC_HOME/tooling/scripts/verify-public-sync-systemd.sh"
```

</details>

<details>
<summary><strong>Aggiornare un servizio di sincronizzazione già installato</strong></summary>

Aggiorna solo la copia degli strumenti. Evita `git pull` nella cartella dello stack attivo.

```bash
SYNC_HOME=/home/pi/.local/share/streams-aio-public-sync
git -C "$SYNC_HOME/tooling" pull --ff-only &&
"$SYNC_HOME/venv/bin/python" -m pip install -r "$SYNC_HOME/tooling/scripts/requirements-public-sync.txt" &&
"$SYNC_HOME/venv/bin/python" -B "$SYNC_HOME/tooling/scripts/sync-public-stack.py" \
  --source /home/pi/streams-aio --seamless
```

Se cambiano le regole o le unità systemd, ripeti il passaggio 3 della prima installazione dopo il controllo riuscito. [Dettagli delle unità](docs/SEAMLESS-PUBLIC-SYNC.md#enable-on-docker-stack)

</details>

## Ripristinare su un nuovo host

1. **Prepara due VM Ubuntu** con IP distinti, SSH e sudo. Conserva fuori dalle VM la chiave privata age e l’accesso a entrambi i repository.
2. **Apri la [Recovery GUI](https://github.com/dav1dera/streams-aio-recovery-gui)**. Seleziona un backup completo schema 2 e lascia il commit associato. Per NPM 2.17.1 usa la [dev.13](https://github.com/dav1dera/streams-aio-recovery-gui/releases/tag/v0.5.0-dev.13) o una versione successiva compatibile.
3. **Prepara la rete.** Aggiorna manualmente i DNS locali in AdGuard, gli eventuali record pubblici e gli inoltri TCP 80/443 del router verso la VM dello stack. Per una sostituzione definitiva evita istanze concorrenti.
4. **Scegli il percorso.** Usa **Crea da zero** su due VM vuote oppure **Rileva e continua** sulle stesse VM con il backup del tentativo interrotto. Con lo schema 2 non servono export JSON aggiuntivi per AIO.
5. **Verifica il risultato.** Controlla login, HTTPS, addon Stremio e riavvio. Cache e database ricostruibili possono ripartire vuoti. In produzione reinstalla [la sincronizzazione pubblica](#attivare-la-sincronizzazione) e [il backup privato](https://github.com/dav1dera/streams-aio-dr#install-on-docker-stack) e verifica la pubblicazione di un nuovo backup.

## Tenere le guide locali allineate

<details>
<summary><strong>Copiare sulla VM solo i documenti aggiornati su GitHub</strong></summary>

Il servizio preserva le guide aggiornate su GitHub finché la copia locale rimane invariata. Un nuovo intervento sul documento locale può sostituire l’edizione pubblicata. Confronta le versioni prima di copiarle. Esegui come `pi`, senza sudo.

```bash
SYNC_HOME=/home/pi/.local/share/streams-aio-public-sync
git -C "$SYNC_HOME/tooling" pull --ff-only &&
"$SYNC_HOME/venv/bin/python" -B "$SYNC_HOME/tooling/scripts/install-local-guides.py" \
  --source /home/pi/streams-aio
```

Dopo aver controllato le differenze, applica nella stessa sessione.

```bash
"$SYNC_HOME/venv/bin/python" -B "$SYNC_HOME/tooling/scripts/install-local-guides.py" \
  --source /home/pi/streams-aio --apply
```

Lo strumento copia README, guide e immagini previste, verifica le impronte SHA-256 e salva i documenti locali sostituiti sotto `~/.local/state/streams-aio-guide-updates/`. Compose, ENV e container rimangono invariati.

</details>

---

**Approfondimenti** · [Esempi pratici](docs/ESEMPI-PRATICI.md) · [Regole di sincronizzazione](docs/SEAMLESS-PUBLIC-SYNC.md) · [Manifest DR](config/dr-manifest.yaml) · [Inventario pubblico](config/public-stack-layout.json) · [Proxy e certificati](docs/NPM-RECOVERY.md)

**Procedure precedenti** · [Sincronizzazione a schema fisso](docs/PUBLIC-STACK-SYNC.md) · [Bootstrap](docs/BOOTSTRAP.md) · [Recupero manuale schema 1](docs/DISASTER-RECOVERY.md) · [Export e import AIO](docs/AIO-EXPORT-IMPORT.md)
