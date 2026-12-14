# Recall для Mac

Recall записує й розшифровує дзвінки, збирає пошту, Telegram і документи в локальний архів, а потім відповідає на питання по ньому через Claude. Це версія для macOS, зроблена на основі [Black-coffe/recall](https://github.com/Black-coffe/recall) (оригінальний опис: [README.upstream.md](README.upstream.md), [українською](README.upstream.uk.md)).

Recall працює повністю на вашому Mac: база, записи дзвінків і моделі лежать локально. У мережу йдуть лише запити до Claude (якщо ви введете свій ключ) і зашифрована резервна копія (якщо її налаштувати). У репозиторії немає нічиїх ключів чи даних: кожен вписує свої.

## Найпростіше: встановити з Claude Code

Відкрийте Термінал, запустіть Claude Code і дайте йому промпт:

> Розгорни Recall для Mac з https://github.com/vvdurban-bot/recall-for-mac за файлом README.md, крок за кроком. Перед кожною командою, яка щось встановлює, коротко скажи, що вона робить. Питай мене, коли треба щось ввести, підтвердити або дозволити в macOS. Ключі й паролі я вводжу сам у вікнах, які відкривають скрипти, або на сторінці Settings, а не в чат.

Нижче ті самі кроки для ручного встановлення.

## Що потрібно

- Mac з Apple Silicon: M1, M2, M3, M4 або новіший. Mac на Intel не підтримується (див. крок 1).
- macOS 14.4 або новіша.
- 16 ГБ пам'яті мінімум, краще 24 ГБ і більше.
- Близько 30 ГБ на диску для програми й моделей, плюс місце для вашого архіву.
- Пароль адміністратора Mac (для Homebrew).
- 1–2 години: найдовше завантажуються пакети й моделі.

## Крок 1. Перевірте процесор і версію macOS

```bash
uname -m
sw_vers -productVersion
```

- `arm64` означає Apple Silicon, можна продовжувати.
- `x86_64` означає Intel. На такому Mac ця версія не запрацює: розшифровка йде через MLX, який є лише для Apple Silicon, а помічник запису звуку (`macos/recall-audio`) збирається тільки під arm64.
- Якщо на Mac з M-процесором бачите `x86_64`, Термінал запущено через Rosetta. Закрийте Термінал, у Finder → Програми → Утиліти → Термінал → «Отримати інформацію» зніміть галочку «Відкривати за допомогою Rosetta» і перевірте ще раз.
- Версія macOS має бути 14.4 або вище. Якщо нижча, спершу оновіть macOS.

## Крок 2. Інструменти розробника Apple

```bash
xcode-select --install
```

Відкриється вікно, натисніть «Встановити». Це компілятор Swift, яким збирається Recall.app. Якщо Термінал пише, що вже встановлено, переходьте далі.

## Крок 3. Homebrew

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Інсталятор попросить пароль від Mac (символи при введенні не видно, це нормально). Наприкінці він покаже блок «Next steps»: виконайте ці команди. Зазвичай це:

```bash
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"
```

Перевірка: `brew --version` має показати номер версії.

## Крок 4. Пакети

```bash
brew install python@3.12 ffmpeg tesseract tesseract-lang ollama restic node
```

- `python@3.12`: Python, на якому працює Recall.
- `ffmpeg`: декодування аудіо й відео.
- `tesseract`, `tesseract-lang`: розпізнавання тексту на скриншотах і сканах.
- `ollama`: локальна модель для задач і ко-пілота дзвінків (крок 10).
- `restic`: зашифрована резервна копія (крок 12, за бажанням).
- `node`: потрібен лише для частини тестів, можна не ставити.

## Крок 5. Код

Папку кладіть у домашню, а **не** на Робочий стіл і не в Документи: вони часто синхронізуються з iCloud, тоді база й записи потрапляють у хмару, а macOS блокує до них доступ.

```bash
git clone https://github.com/vvdurban-bot/recall-for-mac.git ~/Recall
cd ~/Recall
```

## Крок 6. Python-середовище

```bash
/opt/homebrew/bin/python3.12 -m venv .venv
.venv/bin/python -m pip install -U pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -r macos/requirements-mac.txt
```

Останню команду запускайте окремо і після попередньої: вона ставить пакети для Mac (MLX, мікрофон) і новішу faster-whisper поверх загальних.

## Крок 7. Файл налаштувань `.env`

```bash
cp .env.example .env
open -e .env
```

`.env` — ваш особистий файл, у ньому зберігатимуться ваші ключі. Він є в `.gitignore`, тож у git не потрапляє. Нікому його не пересилайте.

У `.env.example` усі ключі порожні й закоментовані (`# НАЗВА=`). Щоб задати значення, приберіть `# ` на початку рядка і впишіть його після `=`. Одразу варто задати:

- `TELEGRAM_SELF_NAME="Ім'я Прізвище"`: як вас звати. Так Recall відрізняє ваші задачі від чужих.
- `RECALL_IMPORT_DIRS` і `RECALL_IMPORT_LOOSE`: папки з документами, які Recall щоночі додає в архів (крок 11). Кілька папок пишуться через `:`, повним шляхом, наприклад `RECALL_IMPORT_DIRS="/Users/ваше_імʼя/Documents/Робота"`. Своє ім'я користувача покаже команда `echo $HOME`.

Збережіть файл (Cmd+S).

## Крок 8. Програма Recall.app

```bash
macos/build_app.sh
open /Applications/Recall.app
```

Recall відкриється у власному вікні й сам запустить сервер (http://127.0.0.1:5050). Перший запуск довгий, бо завантажуються моделі розшифровки й пошуку. Лог: `~/Library/Logs/Recall/server.log`.

macOS спитає дозвіл на мікрофон і на запис звуку системи: дозвольте. Після кожного перезбирання (`build_app.sh`) macOS може спитати ще раз, це нормально.

## Крок 9. Ваші ключі: що, де взяти і куди вписати

Recall працює і без ключів, просто з меншою кількістю функцій. Кожен ключ має бути ваш, на ваш власний акаунт. Не вставляйте ключі в чати, листи чи в код, тільки в місця, вказані нижче.

**Claude API** (картки дзвінків, задачі з листів і Telegram, «Запитати архів»)
- Де взяти: console.anthropic.com → API Keys (на акаунті має бути баланс).
- Куди: Recall → Settings → AI · Claude. Recall сам запише ключ у `.env` як `ANTHROPIC_API_KEY`.

**Hugging Face** (розпізнавання, хто говорить)
- Де взяти: на huggingface.co прийміть умови моделей `pyannote/speaker-diarization-3.1` і `pyannote/segmentation-3.0`, потім Settings → Access Tokens → новий токен типу Read.
- Куди: `open macos/hf_setup.command` (записує `HF_TOKEN`).

**Telegram** (ваші чати в архіві)
- Де взяти: my.telegram.org → API development tools → `api_id` і `api_hash`.
- Куди: `open macos/telegram_setup.command` (записує `TELEGRAM_API_ID` і `TELEGRAM_API_HASH`), потім відскануйте QR-код у Telegram на телефоні.
- Після входу в папці з'явиться файл `telegram.session`. Це доступ до вашого Telegram: він лишається тільки на вашому Mac і в git не потрапляє.

**Telegram-бот** (ранкові зведення в Telegram)
- Де взяти: у Telegram напишіть @BotFather → `/newbot` → отримаєте токен.
- Куди: `open macos/tgbot_setup.command` (записує `TELEGRAM_BOT_TOKEN` і `TELEGRAM_BOT_CHAT_ID`), потім натисніть START у своєму боті.

**Пошта Gmail / Google Workspace**
- Де взяти: myaccount.google.com → Безпека → Паролі програм (потрібна двоетапна перевірка).
- Куди: Recall → Settings → Пошта. Пароль зберігається у Связці ключів macOS (Keychain), а не в `.env`.

**Календар**
- Ключ не потрібен: Системні параметри → Інтернет-акаунти → додати Google, потім Recall → Settings → Calendars → «Підключити Календар Mac».

**Резервна копія**
- `open macos/backup_setup.command` (крок 12) сам створить пароль копії й запише `RESTIC_PASSWORD`.

Кожен `.command` питає секрет у прихованому вікні Mac і сам записує його в `.env`, на екрані він не з'являється. Якщо вписуєте ключ у `.env` вручну, після збереження перезапустіть Recall: Cmd+Q і відкрити знову.

## Крок 10. Локальна модель

Потрібна для задач із Telegram, ко-пілота дзвінків і створення задачі голосом.

```bash
brew services start ollama
ollama pull qwen2.5:7b-instruct
```

## Крок 11. Нічні й денні завдання

```bash
macos/build_nightly_app.sh       # маленька фонова програма для нічних завдань
macos/install_schedules.sh       # автозапуск Recall + 03:30 щоночі + задачі з Telegram о 13:00 і 18:00
```

- Щоночі о 03:30 Recall додає нові документи з папок `RECALL_IMPORT_DIRS` (з підпапками) і `RECALL_IMPORT_LOOSE` (лише файли зверху, наприклад `~/Desktop`), витягує задачі з Telegram, прибирає повтори задач і робить резервну копію.
- Першого разу macOS спитає для «Recall Nightly» доступ до Робочого столу й Google Диска: дозвольте.
- Перший великий імпорт папки краще зробити вручну, бо він довгий: `.venv/bin/python macos/import_docs.py --workers 3 ~/Documents/Робота`
- Логи: `~/Library/Logs/Recall/` (`import_docs.log`, `tg_tasks.log`, `tasks.log`, `backup.log`).
- Прибрати розклад: `macos/install_schedules.sh --remove`.

## Крок 12. Резервна копія (за бажанням)

Встановіть Google Drive для Mac і увійдіть у нього, потім:

```bash
open macos/backup_setup.command
```

Скрипт створить пароль копії й покаже його ОДИН раз. Збережіть його в менеджері паролів: без нього копію не відновити.

## Крок 13. Claude Desktop і Claude Code бачать ваш архів (MCP)

Додайте в `~/Library/Application Support/Claude/claude_desktop_config.json` (замість `ваше_імʼя` — те, що показує `echo $HOME`):

```json
{ "mcpServers": { "recall": { "command": "/Users/ваше_імʼя/Recall/.venv/bin/python",
                              "args": ["/Users/ваше_імʼя/Recall/mcp_server.py"] } } }
```

Перезапустіть Claude Desktop.

## Що лишається тільки на вашому Mac

Усе це вже в `.gitignore` і в git не потрапляє: `.env` (ключі), `telegram.session`, база `whisper_history.db`, папки `recordings/`, `transcripts/`, `telegram_media/`, `uploads/`, `db_backups/`, логи й аудіофайли. Якщо колись робитимете власний форк, перед `git push` перевірте `git status`.

## Оновлення

```bash
cd ~/Recall
git pull
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -r macos/requirements-mac.txt
macos/build_app.sh
```

## Якщо щось не працює

- Лог сервера: `~/Library/Logs/Recall/server.log`.
- Recall не пише мікрофон: Системні параметри → Приватність і безпека → Мікрофон → увімкніть Recall.
- Перезапуск: закрийте вікно (Cmd+Q) і відкрийте знову. Не робіть цього під час запису дзвінка.

## Як влаштовано на Mac

- Розшифровка на графіці Apple (MLX): `whisper_manager_new.py`, обирається автоматично.
- Мікрофон: `app/services/recording/mac_audio.py` (CoreAudio через sounddevice).
- Звук системи й окремих програм, Календар Mac: помічник `macos/bin/recall-audio` (Swift, `macos/recall-audio/`), збирає `macos/build.sh`.
- Вікно Recall, перезапуск сервера, рядок меню: `macos/RecallApp/main.swift`.
- Нічні завдання: `macos/RecallNightlyApp/` → `macos/nightly.sh` → `macos/backup.sh`.
- Вікна «Записати?» і сповіщення: `app/services/mac_ui.py`.

Для розробників: після змін у JavaScript/CSS збільшуйте `VERSION` у `static/sw.js`, інакше браузер покаже старі файли. Тести: `.venv/bin/python -m pytest -q tests/<файл>`; кілька тестів для Windows на Mac не проходять, це відомо.
