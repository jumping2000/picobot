# Skill

🇮🇹 Italiano · 🇬🇧 [English](../en/skills.md) · ⬅️ [Indice](index.md)

Le skill sono pacchetti di istruzioni che insegnano al **ComplexTeam** un compito specifico (per esempio creare file
Word, PowerPoint o Excel). Sono globali: tutti gli utenti vedono le stesse skill.

## Formato

Una skill è una cartella in formato [Agent Skills](https://docs.anthropic.com/en/docs/agents-and-tools/agent-skills):

```
skills/
└── docx/
    ├── SKILL.md          # obbligatorio, con frontmatter YAML
    ├── scripts/          # opzionale: script (.py, .js) che gli agenti possono leggere ed eseguire nel sandbox
    ├── requirements.txt  # opzionale: dipendenze Python
    ├── package.json      # opzionale: dipendenze Node ("dependencies")
    └── apt.txt           # opzionale: pacchetti Debian
```

```markdown
---
name: docx
description: Crea e modifica documenti Word con revisioni, commenti e formattazione.
---
# Istruzioni
...
```

Regole di validazione:

- il nome della cartella deve essere uguale a `name` e rispettare `^[a-z0-9-]{1,64}$`;
- `description` non deve essere vuota;
- le cartelle che iniziano con `.` o `_` sono ignorate;
- la CLI di amministrazione (e i comandi da chat) rifiutano anche symlink e skill oltre 50 MB.

Le cartelle non valide vengono saltate e registrate nel log (`Skill '<nome>' ignorata: <motivo>`).

## Installare e rimuovere

**A mano:** copia la cartella in `./skills/` (montata su `/app/skills`); cancellala per
disinstallare. Il bot vede la modifica alla **richiesta successiva, senza riavvio**.

**CLI di amministrazione** (sull'host; fa tutti i controlli e installa in modo atomico):

```bash
uv run picobot skills add /percorso/docx              # cartella
uv run picobot skills add skill.zip                   # zip (path traversal e symlink rifiutati)
uv run picobot skills add https://github.com/org/repo.git   # repository git (serve git)
uv run picobot skills add skill.zip --force           # sostituisce una skill gia' installata
uv run picobot skills list
uv run picobot skills remove docx
uv run picobot skills validate                        # cartelle che il bot ignorerebbe (exit 1 se ce ne sono)
uv run picobot skills --dir /altra/cartella list      # cartella diversa
```

Cartella di default: `SKILLS_DIR` se esiste, altrimenti `./skills`. La sorgente può avere `SKILL.md` alla radice o
in un'unica sottocartella.

> [!NOTE]
> Le skill non si installano dall'API. Da Telegram e dalla chat CLI vedi la sezione seguente.

## Da Telegram e dalla chat CLI

| Canale | Comando | Sorgente |
|---|---|---|
| Telegram | `/skill_add <url>` | URL `https://` che finisce in `.zip` (prima di `?` e `#`, maiuscole comprese): zip scaricato. Ogni altro URL `https://`: repository git |
| Telegram | allegato `.zip` con didascalia `/skill_add` | lo zip allegato (al massimo `MAX_UPLOAD_MB`) |
| Chat CLI | `/skill_add <percorso o url>` | percorso locale (cartella o `.zip`), oppure un URL come sopra |
| Entrambi | `/skill_remove <nome>` | — |

- **Solo gli amministratori.** Su Telegram serve l'id in `ADMIN_USER_IDS` (in `.env`, vedi
  [Configurazione](configuration.md)); con la chiave vuota i comandi sono spenti per tutti, e `ALLOW_ALL_USERS=true`
  da solo non rende admin nessuno. Gli altri utenti ricevono un rifiuto. Nella chat CLI i comandi sono sempre permessi: chi apre la
  CLI ha già una shell nel container.
- **Percorsi locali solo dalla CLI.** Da Telegram sono accettati solo URL o allegati, e solo `https://`.
- **Esito.** Il bot risponde con nome e descrizione della skill, le dipendenze dichiarate (`requirements.txt`,
  `package.json`, `apt.txt`) e un avviso se contiene `scripts/`. La skill è attiva dalla richiesta successiva.
- **Skill già presente.** Il bot chiede se sostituirla: bottoni "Conferma"/"Annulla" su Telegram, `[y/N]` nella CLI. Senza risposta
  entro `CONFIRM_TIMEOUT_S` non sostituisce nulla.
- **Dipendenze.** Da chat il bot le **segnala** ma non le installa: sull'host lancia
  `uv run picobot skills deps --write` e ricostruisci l'immagine (vedi [Dipendenze](#dipendenze-punti-di-estensione)).
- **Log.** Ogni installazione e rimozione, riuscita o fallita, finisce nel log a livello INFO con utente, canale,
  sorgente (senza credenziali né query) ed esito.

Limiti:

- niente link a una sottocartella di un repository (`github.com/<org>/<repo>/tree/<ramo>/<percorso>`) né repository
  con più skill: `SKILL.md` deve stare alla radice o in un'unica sottocartella;
- niente repository privati né credenziali git (il clone non chiede mai username o password);
- da chat git non segue i redirect HTTP: un URL che risponde con un redirect (per esempio `www.github.com` al posto
  di `github.com`) fallisce e il bot chiede l'URL attuale (su GitLab, per esempio, con `.git` alla fine). Un repository GitHub rinominato o trasferito si clona
  comunque;
- zip scaricato al massimo 50 MB, con timeout complessivo di 120 s; `git clone` con timeout di 120 s;
- gli host in rete locale o privata sono rifiutati (vedi [Sicurezza](security.md#installazione-delle-skill)).

Se il bot risponde che non può scrivere nella cartella delle skill, sull'host: `sudo chown -R 1000 skills`.

> [!IMPORTANT]
> **Aggiornando da una versione precedente**, `./skills` era montata in sola lettura. Ora il compose la monta in
> lettura e scrittura e l'utente del container (UID 1000) deve poterci scrivere: `sudo chown -R 1000 skills`.
> Se il tuo utente sull'host ha UID 1000 (il primo utente di una tipica installazione Linux), copiare cartelle in
> `./skills` e usare `picobot skills add` continuano a funzionare come prima; con un altro UID servono `sudo`
> oppure i comandi da chat. Docker Desktop su Mac e Windows non è interessato.

## Come le usano gli agenti

1. Il router conosce solo i **nomi** delle skill (fino a `SKILLS_ROUTER_HINT_MAX` = 15) per decidere quando
   delegare al ComplexTeam (circa 6 token per nome a ogni chiamata).
2. I membri del ComplexTeam ricevono uno snippet di lunghezza fissa e chiamano `list_skills(compito)`, che ordina le
   skill per pertinenza (circa 40 token per skill, una volta per task, max `SKILLS_LIST_MAX`).
3. Leggono quella pertinente con `get_skill_instructions(nome)` e i suoi riferimenti.
4. L'Analyst o il Writer scrivono il codice e lo lanciano con `run_python` / `run_node`, oppure eseguono uno script
   della skill: lo leggono con `get_skill_script` (sola lettura) e lo lanciano con
   `run_skill_script(skill, script, args)`.
5. Gli script delle skill girano nel **sandbox di PicoBot**, come il codice generato: ambiente ripulito (nessuna
   chiave API), timeout, limiti di CPU e memoria, cartella di lavoro = workspace (i file vanno in `outputs/`). Solo
   `.py` (Python) e `.js` / `.mjs` / `.cjs` (Node); le altre estensioni vengono rifiutate.
6. Le regole sono le stesse per ogni tipo di codice: `code.allow_code: false` blocca tutto; su Telegram e nella CLI
   la **prima** esecuzione di una richiesta chiede la tua conferma e la risposta vale per il resto della richiesta;
   ogni esecuzione conta per `CODE_MAX_RUNS` e finisce nel log. Vedi [security.md](security.md).

## Dipendenze (punti di estensione)

Le librerie richieste dalle skill vengono installate nell'immagine Docker tramite quattro file:

| File | Contenuto | Installato con |
|---|---|---|
| `deps/apt.txt` | Pacchetti Debian (`pacchetto` o `pacchetto=versione`) | `apt-get install` |
| `deps/pip.txt` | Librerie Python, versione esatta (`openpyxl==3.1.5`) | `uv pip install` nel venv del bot |
| `deps/npm.txt` | Pacchetti Node globali, versione esatta (`docx@9.9.0`) | `npm install -g` (trovati via `NODE_PATH`) |
| `deps/setup.sh` | Hook libero, eseguito come root durante la build | `bash` |

Una dipendenza per riga, con un commento `# skill: <nome>` che indica la skill che la richiede. Già presenti quelle
delle skill Office di Anthropic (vedi sotto).

```bash
uv run picobot skills deps            # dichiarate dalle skill (requirements.txt, package.json, apt.txt) ma assenti da deps/
uv run picobot skills deps --write    # le aggiunge a deps/*.txt (non installa nulla)
docker compose -f compose-build.yaml up -d --build   # l'immagine pronta di compose.yaml non le contiene
```

Se non usi le skill Office né librerie personalizzate in `deps/`, puoi saltare l'intero blocco impostando
`WITH_SKILL_DEPS=false` in `.env` (oppure `docker compose -f compose-build.yaml build --build-arg WITH_SKILL_DEPS=false`):
l'immagine scende da `1,61 GB` (`1,17 GB` reali) a `947 MB` (`688 MB` reali) mantenendo `node`/`npx`, `uv`/`uvx`, `git` e `curl`.

Il confronto avviene per nome del pacchetto, non per versione.

## Skill Office di esempio

> [!CAUTION]
> Le skill di esempio `docx`, `pdf`, `pptx` e `xlsx` hanno licenza "All rights reserved" (termini Anthropic): solo
> uso personale, non ridistribuirle. `skills/` è in `.gitignore`.

`deps/` contiene già quello che serve alle quattro skill, tranne LibreOffice:

| File | Pacchetti | Skill |
|---|---|---|
| `deps/pip.txt` | `pdfplumber`, `pdf2image`, `reportlab` | pdf |
| `deps/pip.txt` | `markitdown[docx,pptx,xlsx,pdf]` (porta anche `python-pptx`) | pptx, xlsx |
| `deps/pip.txt` | `openpyxl` | xlsx |
| `deps/npm.txt` | `docx`, `pptxgenjs`, `react`, `react-dom`, `react-icons`, `sharp` | docx, pptx |
| `deps/apt.txt` | `poppler-utils` (`pdftoppm`, `pdftotext`), `pandoc`, `qpdf` | pdf, docx, pptx |

`pypdf`, `python-docx`, `lxml`, `pandas` e `numpy` arrivano già con le dipendenze del bot. `defusedxml` e `Pillow`
no: nell'immagine Docker arrivano solo da `deps/pip.txt` (`defusedxml` da `markitdown`; `Pillow` da `pdf2image`,
`pdfplumber`, `python-pptx` e `reportlab`), quindi non commentare quelle righe se usi le skill che ne hanno bisogno.
Dopo una modifica a `deps/`: `docker compose -f compose-build.yaml up -d --build`.

Cosa non funziona:

- **Senza LibreOffice** (escluso: circa 500 MB in più) il bot **crea** i file ma non può validarli né convertirli:
  `soffice.py`, `recalc.py` (le formule di Excel si calcolano all'apertura), `accept_changes.py`, `thumbnail.py`,
  le anteprime e le conversioni `.doc`/`.ppt`. Aggiungere `libreoffice` a `deps/apt.txt` dovrebbe abilitarle,
  ma serve anche più memoria di quella concessa al sandbox Python (768 MB) e la configurazione non è coperta dai test.
- **OCR** (`pytesseract` + `tesseract-ocr`) e `pdftk` non sono installati.
- `run_skill_script` vede solo i file in cima a `scripts/`: gli script in sottocartelle come `scripts/office/` non si
  lanciano così.
- PicoBot non ha un tool shell: comandi come `markitdown`, `pandoc`, `pdftoppm` e `qpdf` l'agente li lancia con
  `subprocess` dentro `run_python`.
