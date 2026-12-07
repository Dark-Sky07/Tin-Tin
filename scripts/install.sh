#!/usr/bin/env bash
#
#  TinTin VPN Bot — one-command installer
#  https://github.com/Dark-Sky07/Tin-Tin
#
#  What this does (all automatically):
#    1. Detects OS + package manager (Debian/Ubuntu, RHEL/Fedora/Rocky/Alma, Arch, Alpine)
#    2. Installs system packages (python, venv, pip, build tools, ca-certificates, tzdata, sqlite3)
#       — and, on Debian/Ubuntu, the deadsnakes PPA if the distro python is older than 3.10
#    3. Creates an unprivileged service user
#    4. Copies the project to /opt/tintin (or an existing dir, upgrading in place)
#    5. Creates a virtualenv and installs requirements.txt
#    6. Generates SECRET_ENCRYPTION_KEY + BACKUP_PASSWORD (or reuses existing ones)
#    7. Writes .env interactively (token, admin id, public URL) — or non-interactively via flags
#    8. Runs Alembic migrations
#    9. Runs `python -m app.tools.doctor` and shows the report
#   10. Installs and starts a systemd unit (default) or a Docker Compose stack
#
#  Usage:
#    sudo bash scripts/install.sh                 # interactive, systemd
#    sudo bash scripts/install.sh --docker        # Docker Compose instead of systemd
#    sudo bash scripts/install.sh --uninstall     # remove service (keeps data unless --purge)
#
#  Non-interactive (unattended):
#    sudo BOT_TOKEN=123:abc ADMIN_ID=42 bash scripts/install.sh --yes \
#         --public-url https://bot.example.com
#
#  Flags:
#    -y, --yes            never prompt (requires BOT_TOKEN and ADMIN_ID)
#        --docker         install with Docker Compose instead of systemd
#        --dir PATH       install directory (default: /opt/tintin)
#        --user NAME      service user (default: tintin)
#        --public-url URL PUBLIC_BASE_URL for gateway callbacks
#        --python PATH    use a specific python3 interpreter
#        --uninstall      stop and remove the systemd unit / compose stack
#        --purge          with --uninstall: also delete install dir (DB, backups, secrets!)
#        --no-doctor      skip the post-install health report
#        --skip-packages  do not touch the OS package manager
#    -h, --help           this help
#
set -Eeuo pipefail

# ─────────────────────────────────────────── constants ───────────────────────────────────────────
readonly SCRIPT_NAME="tintin-install"
readonly REPO_URL="${REPO_URL:-https://github.com/Dark-Sky07/Tin-Tin.git}"
readonly REPO_BRANCH="${REPO_BRANCH:-main}"
readonly MIN_PY_MINOR=10          # python 3.10+ (3.12 preferred when present)

INSTALL_DIR="/opt/tintin"
SERVICE_USER="tintin"
MODE="systemd"          # systemd | docker
ASSUME_YES=0
SKIP_PACKAGES=0
SKIP_DOCTOR=0
UNINSTALL=0
PURGE=0
PUBLIC_URL=""
PYTHON_BIN=""
SRC_DIR=""

# ─────────────────────────────────────────── pretty output ───────────────────────────────────────
if [[ -t 1 ]]; then
  BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; GREEN=$'\033[32m'
  YELLOW=$'\033[33m'; BLUE=$'\033[36m'; RESET=$'\033[0m'
else
  BOLD=""; DIM=""; RED=""; GREEN=""; YELLOW=""; BLUE=""; RESET=""
fi

STEP=0
step()  { STEP=$((STEP+1)); printf '\n%s▶ [%02d] %s%s\n' "${BOLD}${BLUE}" "$STEP" "$*" "${RESET}"; }
ok()    { printf '  %s✔%s %s\n' "$GREEN" "$RESET" "$*"; }
info()  { printf '  %s•%s %s\n' "$DIM" "$RESET" "$*"; }
warn()  { printf '  %s!%s %s\n' "$YELLOW" "$RESET" "$*"; }
die()   { printf '\n%s✘ %s%s\n\n' "$RED" "$*" "${RESET}" >&2; exit 1; }

on_error() {
  local line=$1 cmd=$2
  printf '\n%s✘ نصب در خط %s متوقف شد: %s%s\n' "$RED" "$line" "$cmd" "$RESET" >&2
  printf '%s  گزارش کامل: /var/log/%s.log   (یا: bash %s --help)%s\n\n' "$DIM" "$SCRIPT_NAME" "$0" "$RESET" >&2
}
trap 'on_error "$LINENO" "$BASH_COMMAND"' ERR

log_file="/var/log/${SCRIPT_NAME}.log"
if ! { mkdir -p /var/log 2>/dev/null && touch "$log_file" 2>/dev/null; }; then
  log_file="${TMPDIR:-/tmp}/${SCRIPT_NAME}.log"
fi
# Tee everything (installer output + child commands) into the log when we can
if touch "$log_file" 2>/dev/null; then
  exec > >(tee -a "$log_file") 2>&1
fi

# ─────────────────────────────────────────── args ────────────────────────────────────────────────
usage() { sed -n '3,40p' "$0" | sed 's/^#  \{0,1\}//'; exit 0; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    -y|--yes)        ASSUME_YES=1 ;;
    --docker)        MODE="docker" ;;
    --dir)           INSTALL_DIR="${2:?--dir needs a path}"; shift ;;
    --user)          SERVICE_USER="${2:?--user needs a name}"; shift ;;
    --public-url)    PUBLIC_URL="${2:?--public-url needs a URL}"; shift ;;
    --python)        PYTHON_BIN="${2:?--python needs a path}"; shift ;;
    --uninstall)     UNINSTALL=1 ;;
    --purge)         PURGE=1 ;;
    --skip-packages) SKIP_PACKAGES=1 ;;
    --no-doctor)     SKIP_DOCTOR=1 ;;
    -h|--help)       usage ;;
    *)               die "گزینهٔ ناشناخته: $1  (برای راهنما: --help)" ;;
  esac
  shift
done

[[ $EUID -eq 0 || -n "${TINTIN_INSTALL_TEST:-}" ]] || die "این اسکریپت باید با sudo اجرا شود:  sudo bash $0"

# ─────────────────────────────────────────── helpers ─────────────────────────────────────────────
have() { command -v "$1" >/dev/null 2>&1; }

random_secret() {  # 32 url-safe chars
  if have openssl; then openssl rand -base64 32 | tr -d '\n/+=' | cut -c1-32
  else head -c 48 /dev/urandom | base64 | tr -d '\n/+=' | cut -c1-32; fi
}

fernet_key() {
  if have openssl; then printf '%s' "$(openssl rand -hex 32 | xxd -r -p | base64 | tr '+/' '-_' | tr -d '\n')"
  else "$PY" - <<'PYEOF'
import base64, os
print(base64.urlsafe_b64encode(os.urandom(32)).decode())
PYEOF
  fi
}

ask() {  # ask "question" "default" -> REPLY
  local prompt="$1" default="${2:-}" answer=""
  if [[ $ASSUME_YES -eq 1 ]]; then REPLY="$default"; return 0; fi
  if [[ -t 0 ]]; then
    if [[ -n "$default" ]]; then read -r -p "  $prompt [$default]: " answer || true
    else read -r -p "  $prompt: " answer || true; fi
  fi
  REPLY="${answer:-$default}"
}

ask_secret() {  # ask without echo
  local prompt="$1" answer=""
  if [[ $ASSUME_YES -eq 1 ]]; then REPLY=""; return 0; fi
  if [[ -t 0 ]]; then read -r -s -p "  $prompt: " answer || true; echo; fi
  REPLY="$answer"
}

confirm() {  # confirm "question" -> 0 yes / 1 no
  local prompt="$1" answer=""
  [[ $ASSUME_YES -eq 1 ]] && return 0
  [[ -t 0 ]] || return 1
  read -r -p "  $prompt [y/N]: " answer || true
  [[ "${answer,,}" == y || "${answer,,}" == yes ]]
}

# ─────────────────────────────────────────── 1. OS detection ─────────────────────────────────────
OS_ID=""; OS_LIKE=""; OS_NAME=""; PKG=""
detect_os() {
  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    OS_ID="${ID:-}"; OS_LIKE="${ID_LIKE:-}"; OS_NAME="${PRETTY_NAME:-$OS_ID}"
  fi
  case " $OS_ID $OS_LIKE " in
    *debian*|*ubuntu*)               PKG="apt" ;;
    *rhel*|*fedora*|*centos*|*rocky*|*almalinux*) PKG="dnf"; have dnf || PKG="yum" ;;
    *arch*)                          PKG="pacman" ;;
    *alpine*)                        PKG="apk" ;;
    *) if have apt-get; then PKG="apt"
       elif have dnf; then PKG="dnf"
       elif have yum; then PKG="yum"
       elif have pacman; then PKG="pacman"
       elif have apk; then PKG="apk"
       else die "توزیع شما شناسایی نشد. لطفاً پکیج‌ها را دستی نصب کنید یا با --skip-packages اجرا کنید."; fi ;;
  esac
}

install_packages() {  # install_packages pkg1 pkg2 ...
  [[ $# -eq 0 ]] && return 0
  info "نصب بسته‌های سیستمی: $*"
  case "$PKG" in
    apt)
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y -qq --no-install-recommends "$@" >/dev/null
      ;;
    dnf) dnf install -y -q "$@" >/dev/null ;;
    yum) yum install -y -q "$@" >/dev/null ;;
    pacman) pacman -Sy --noconfirm --needed "$@" >/dev/null ;;
    apk) apk add --no-cache "$@" >/dev/null ;;
  esac
}

base_packages() {
  case "$PKG" in
    apt) echo "ca-certificates curl tzdata sqlite3 xz-utils git rsync" ;;
    dnf|yum) echo "ca-certificates curl tzdata sqlite git rsync tar" ;;
    pacman) echo "ca-certificates curl tzdata sqlite git rsync" ;;
    apk) echo "ca-certificates curl tzdata sqlite git rsync" ;;
  esac
}

# ─────────────────────────────────────────── 2. Python discovery ─────────────────────────────────
py_minor() { "$1" -c 'import sys; print(sys.version_info[0]*100+sys.version_info[1])' 2>/dev/null || echo 0; }

find_python() {
  local candidate best="" best_score=0 score
  if [[ -n "$PYTHON_BIN" ]]; then
    [[ -x "$PYTHON_BIN" ]] || die "--python $PYTHON_BIN اجراپذیر نیست"
    (( $(py_minor "$PYTHON_BIN") >= $((300+MIN_PY_MINOR)) )) || die "$PYTHON_BIN قدیمی است (حداقل 3.${MIN_PY_MINOR})"
    PY="$PYTHON_BIN"; ok "پایتون انتخابی: $($PY -V 2>&1)"; return
  fi
  for candidate in "python3.13" "python3.12" "python3.11" "python3.10" "python3" "/usr/bin/python3"; do
    have "$candidate" || continue
    score=$(py_minor "$candidate")
    if (( score >= 300+MIN_PY_MINOR && score > best_score )); then
      best="$candidate"; best_score=$score
    fi
  done
  [[ -n "$best" ]] || return 1
  PY="$best"
  ok "پایتون پیدا شد: $($PY -V 2>&1) ($(command -v "$PY"))"
}

ensure_python() {
  if find_python; then return 0; fi
  warn "پایتون 3.${MIN_PY_MINOR}+ پیدا نشد؛ تلاش برای نصب خودکار…"
  case "$PKG" in
    apt)
      install_packages python3 python3-venv python3-pip python3-dev build-essential libffi-dev
      find_python && return 0
      # distro python is too old -> deadsnakes
      if [[ "$OS_ID" == "ubuntu" ]] || [[ " $OS_LIKE " == *ubuntu* ]]; then
        warn "افزودن مخزن deadsnakes برای پایتون 3.12…"
        install_packages software-properties-common gnupg
        add-apt-repository -y ppa:deadsnakes/ppa >/dev/null
        apt-get update -qq
        install_packages python3.12 python3.12-venv python3.12-dev
      else
        die "پایتون این توزیع قدیمی است. Debian/Ubuntu: مخزن deadsnakes یا منبع پایتون؛ سپس دوباره اجرا کنید."
      fi
      ;;
    dnf|yum) install_packages python3 python3-pip python3-devel gcc gcc-c++ make libffi-devel openssl-devel ;;
    pacman)  install_packages python python-pip base-devel libffi openssl ;;
    apk)     install_packages python3 py3-pip python3-dev build-base libffi-dev openssl-dev ;;
  esac
  find_python || die "نصب پایتون ناموفق بود. با --python /path/to/python3.12 باینری خودتان را بدهید."
}

ensure_venv_module() {
  "$PY" -c 'import venv' >/dev/null 2>&1 && return 0
  case "$PKG" in
    apt)
      local ver; ver=$("$PY" -c 'import sys;print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
      install_packages "python${ver}-venv" || install_packages python3-venv ;;
    dnf|yum) install_packages python3-virtualenv || true ;;
    *) : ;;
  esac
  "$PY" -c 'import venv' >/dev/null 2>&1 || die "ماژول venv پایتون موجود نیست (python3-venv را نصب کنید)."
}

ensure_pip() {
  "$PY" -m pip --version >/dev/null 2>&1 && return 0
  info "نصب pip…"
  if "$PY" -m ensurepip --upgrade >/dev/null 2>&1; then return 0; fi
  case "$PKG" in
    apt) install_packages python3-pip ;;
    dnf|yum) install_packages python3-pip ;;
    pacman) install_packages python-pip ;;
    apk) install_packages py3-pip ;;
  esac
}

# ─────────────────────────────────────────── 3. users & dirs ─────────────────────────────────────
ensure_user() {
  if id "$SERVICE_USER" >/dev/null 2>&1; then
    ok "کاربر سرویس موجود است: $SERVICE_USER"
  else
    if have useradd; then
      useradd --system --create-home --shell /usr/sbin/nologin "$SERVICE_USER" 2>/dev/null \
        || useradd --system --create-home --shell /sbin/nologin "$SERVICE_USER"
    else
      adduser -S -h "/home/$SERVICE_USER" -s /sbin/nologin "$SERVICE_USER"
    fi
    ok "کاربر بدون دسترسی سرویس ساخته شد: $SERVICE_USER"
  fi
}

# find where the sources are: script location (inside a clone) or clone fresh
locate_sources() {
  local here; here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  if [[ -f "$here/requirements.txt" && -d "$here/app" ]]; then
    SRC_DIR="$here"
    ok "منبع پروژه: $SRC_DIR (همین کلون)"
  elif [[ -f "$PWD/requirements.txt" && -d "$PWD/app" ]]; then
    SRC_DIR="$PWD"
    ok "منبع پروژه: $SRC_DIR"
  else
    SRC_DIR="$(mktemp -d)/Tin-Tin"
    info "کلون مخزن در $SRC_DIR…"
    if have git; then
      git clone --depth 1 --branch "$REPO_BRANCH" "$REPO_URL" "$SRC_DIR"
    else
      die "git نصب نیست و اسکریپت خارج از کلون اجرا شده است."
    fi
    ok "منبع پروژه: $SRC_DIR (کلون تازه)"
  fi
}

sync_files() {
  mkdir -p "$INSTALL_DIR"
  local keep=(".env" ".venv" "tintin.db" "tintin.db-wal" "tintin.db-shm" "data" "backups" ".secrets" "google_drive")
  local args=(-a --delete)
  local k
  for k in "${keep[@]}"; do args+=(--exclude "$k"); done
  if have rsync; then
    rsync "${args[@]}" "$SRC_DIR"/ "$INSTALL_DIR"/
  else
    tar -C "$SRC_DIR" --exclude=.env --exclude=.venv --exclude='*.db*' --exclude=data \
        --exclude=backups --exclude=.secrets --exclude=google_drive -cf - . \
      | tar -C "$INSTALL_DIR" -xf -
  fi
  ok "فایل‌ها در $INSTALL_DIR به‌روز شد"
}

# ─────────────────────────────────────────── 4. venv + deps ──────────────────────────────────────
setup_venv() {
  local venv="$INSTALL_DIR/.venv"
  if [[ -x "$venv/bin/python" ]]; then
    ok "virtualenv موجود است؛ به‌روزرسانی…"
  else
    info "ساخت virtualenv با $($PY -V 2>&1)…"
    "$PY" -m venv "$venv"
  fi
  # shellcheck disable=SC1091
  "$venv/bin/python" -m pip install --quiet --upgrade pip setuptools wheel
  info "نصب وابستگی‌های پایتون از requirements.txt (چند دقیقه طول می‌کشد)…"
  if [[ -n "${TINTIN_PIP_CACHE:-}" ]]; then
    # Test/CI speed-up: reuse downloaded wheels. Installs are still complete and verified.
    mkdir -p "$TINTIN_PIP_CACHE"
    "$venv/bin/python" -m pip install --quiet --cache-dir "$TINTIN_PIP_CACHE" -r "$INSTALL_DIR/requirements.txt"
  else
    "$venv/bin/python" -m pip install --quiet -r "$INSTALL_DIR/requirements.txt"
  fi
  ok "وابستگی‌ها نصب شدند: $("$venv/bin/python" -m pip list --format=freeze | wc -l) بسته"
}

setup_docker_mode() {
  step "حالت Docker: نصب Docker و راه‌اندازی سرویس"
  if ! have docker; then
    if have curl; then
      info "نصب Docker از اسکریپت رسمی get.docker.com…"
      curl -fsSL https://get.docker.com | sh
    else
      die "Docker نصب نیست و curl هم موجود نیست."
    fi
  else
    ok "Docker موجود است: $(docker --version 2>/dev/null)"
  fi
  local compose_ok=0
  if docker compose version >/dev/null 2>&1; then compose_ok=1; fi
  if [[ $compose_ok -eq 0 ]] && have docker-compose; then compose_ok=2; fi
  [[ $compose_ok -ne 0 ]] || die "Docker Compose پیدا نشد (پلاگین compose یا docker-compose)."
  ok "Docker Compose آماده است"
  systemctl enable --now docker >/dev/null 2>&1 || true
}

# ─────────────────────────────────────────── 5. secrets + .env ────────────────────────────────────
setup_env() {
  step "پیکربندی .env و رازها"
  local env_file="$INSTALL_DIR/.env"
  local existing_token="" existing_admin="" existing_secret="" existing_backup="" existing_url=""
  if [[ -f "$env_file" ]]; then
    env_get() {  # env_get KEY -> unquoted value from .env
      local raw
      raw="$(grep -E "^$1=" "$env_file" 2>/dev/null | head -n1 | cut -d= -f2- || true)"
      raw="${raw%\"}"; raw="${raw#\"}"          # strip surrounding double quotes
      raw="${raw%\'}"; raw="${raw#\'}"          # strip surrounding single quotes
      printf '%s' "$raw"
    }
    existing_token=$(env_get BOT_TOKEN)
    existing_admin=$(env_get ADMIN_ID)
    existing_secret=$(env_get SECRET_ENCRYPTION_KEY)
    existing_backup=$(env_get BACKUP_PASSWORD)
    existing_url=$(env_get PUBLIC_BASE_URL)
    ok ".env قبلی پیدا شد؛ مقادیر موجود حفظ می‌شوند"
  fi

  local bot_token="${BOT_TOKEN:-$existing_token}"
  local admin_id="${ADMIN_ID:-$existing_admin}"
  local public_url="${PUBLIC_URL:-$existing_url}"

  if [[ -z "$bot_token" || "$bot_token" == *"..."* ]]; then
    if [[ $ASSUME_YES -eq 1 ]]; then die "BOT_TOKEN لازم است (از @BotFather)."; fi
    printf '\n  %sتوکن ربات را از @BotFather بگیرید (مثل 123456789:AAH...)%s\n' "$BOLD" "$RESET"
    while [[ -z "$bot_token" || "$bot_token" != *:* ]]; do
      ask "BOT_TOKEN"
      bot_token="$REPLY"
      [[ "$bot_token" == *:* ]] || warn "توکن باید شامل «:» باشد"
    done
  fi
  if [[ -z "$admin_id" || ! "$admin_id" =~ ^[0-9]+$ ]]; then
    if [[ $ASSUME_YES -eq 1 ]]; then die "ADMIN_ID لازم است (شناسهٔ عددی تلگرام شما)."; fi
    printf '\n  %sشناسهٔ عددی تلگرام خود را از @userinfobot بگیرید%s\n' "$BOLD" "$RESET"
    while [[ ! "${admin_id:-}" =~ ^[0-9]+$ ]]; do
      ask "ADMIN_ID"
      admin_id="$REPLY"
      [[ "$admin_id" =~ ^[0-9]+$ ]] || warn "فقط رقم (مثل 123456789)"
    done
  fi
  if [[ -z "$public_url" ]]; then
    info "برای تأیید خودکار پرداخت آنلاین، آدرس عمومی HTTPS لازم است."
    ask "PUBLIC_BASE_URL (خالی = بعداً تنظیم می‌کنم)" ""
    public_url="$REPLY"
  fi

  local secret_key="${existing_secret:-${SECRET_ENCRYPTION_KEY:-}}"
  local backup_pass="${existing_backup:-${BACKUP_PASSWORD:-}}"
  # Never inherit a weak secret (e.g. a shared CI value) from the environment.
  if [[ -n "$secret_key" && ${#secret_key} -lt 32 ]]; then
    warn "SECRET_ENCRYPTION_KEY محیطی کوتاه است؛ کلید قوی جدید ساخته می‌شود"
    secret_key=""
  fi
  if [[ -n "$backup_pass" && ${#backup_pass} -lt 24 ]]; then
    warn "BACKUP_PASSWORD محیطی کوتاه است؛ رمز قوی جدید ساخته می‌شود"
    backup_pass=""
  fi
  if [[ -z "$secret_key" ]]; then
    secret_key=$("$PY" -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')
    ok "کلید رمزنگاری جدید ساخته شد (SECRET_ENCRYPTION_KEY)"
  fi
  if [[ -z "$backup_pass" ]]; then backup_pass="$(random_secret)$(random_secret)"; ok "رمز بکاپ جدید ساخته شد (BACKUP_PASSWORD)"; fi

  local template="$INSTALL_DIR/.env.example"
  local tmp; tmp="$(mktemp)"
  if [[ -f "$env_file" ]]; then
    cp "$env_file" "$tmp"
  elif [[ -f "$template" ]]; then
    cp "$template" "$tmp"
  else
    : > "$tmp"
  fi

  quote_val() {  # make a value safe for `. ./.env` (dotenv + systemd EnvironmentFile)
    local v="$1"
    v="${v%\"}"; v="${v#\"}"                    # drop pre-existing quotes (idempotent)
    if [[ -z "$v" ]]; then printf '""'; return; fi
    if [[ "$v" =~ ^[A-Za-z0-9_./:@%+-]+$ ]]; then printf '%s' "$v"; return; fi
    v="${v//\\/\\\\}"; v="${v//\"/\\\"}"
    printf '"%s"' "$v"
  }

  set_kv() {  # set_kv FILE KEY VALUE  (replace or append, value quoted)
    local f="$1" k="$2" v="$3"
    if grep -qE "^${k}=" "$f"; then
      python3 - "$f" "$k" "$v" <<'PYEOF'
import sys, re
path, key, value = sys.argv[1], sys.argv[2], sys.argv[3]
lines = open(path, encoding="utf-8").read().splitlines(keepends=True)
out = []
for line in lines:
    if re.match(rf"^{re.escape(key)}=", line):
        out.append(f"{key}={value}\n")
    else:
        out.append(line)
open(path, "w", encoding="utf-8").writelines(out)
PYEOF
    else
      printf '\n%s=%s\n' "$k" "$v" >> "$f"
    fi
  }

  set_kv "$tmp" BOT_TOKEN "$bot_token"
  set_kv "$tmp" ADMIN_ID "$admin_id"
  set_kv "$tmp" SECRET_ENCRYPTION_KEY "$(quote_val "$secret_key")"
  set_kv "$tmp" BACKUP_PASSWORD "$(quote_val "$backup_pass")"
  set_kv "$tmp" BOT_NAME "$(quote_val "${BOT_NAME:-TinTin VPN}")"
  set_kv "$tmp" DATABASE_URL "$(quote_val "sqlite:///$INSTALL_DIR/tintin.db")"
  set_kv "$tmp" SECRETS_DIR "$(quote_val "$INSTALL_DIR/.secrets")"
  set_kv "$tmp" BACKUP_DIR "$(quote_val "$INSTALL_DIR/backups")"
  set_kv "$tmp" PUBLIC_BASE_URL "$(quote_val "$public_url")"
  set_kv "$tmp" AUTO_MIGRATE "1"

  install -m 0600 -o root -g root "$tmp" "$env_file" 2>/dev/null || { cp "$tmp" "$env_file"; chmod 600 "$env_file"; }
  rm -f "$tmp"
  ok ".env نوشته شد (mode 600): $env_file"

  # A copy only readable by root+service user, for the "did you write these down?" warning
  printf '%s\n' "$backup_pass" > "$INSTALL_DIR/.backup-password"
  chmod 600 "$INSTALL_DIR/.backup-password"
  BACKUP_PASS_GENERATED="$backup_pass"
}

# ─────────────────────────────────────────── 6. migrate + doctor ─────────────────────────────────
run_migrations() {
  step "اجرای مهاجرت‌های دیتابیس (Alembic)"
  ( cd "$INSTALL_DIR" && set -a && . ./.env && set +a \
    && "$INSTALL_DIR/.venv/bin/python" -m alembic upgrade head )
  ok "دیتابیس به آخرین نسخه به‌روز شد"
}

run_doctor() {
  [[ $SKIP_DOCTOR -eq 1 ]] && return 0
  step "گزارش سلامت پیش از استارت (doctor)"
  set +e
  ( cd "$INSTALL_DIR" && set -a && . ./.env && set +a \
    && "$INSTALL_DIR/.venv/bin/python" -m app.tools.doctor --no-migrate )
  local rc=$?
  set -e
  if [[ $rc -eq 0 ]]; then ok "هیچ خطای بازدارنده‌ای پیدا نشد"
  else warn "doctor خطاهای بازدارنده گزارش کرد (بالا را ببینید) — سرویس با این حال نصب می‌شود"; fi
}

# ─────────────────────────────────────────── 7. systemd ──────────────────────────────────────────
install_systemd_unit() {
  step "ساخت و فعال‌سازی سرویس systemd"
  if [[ -n "${TINTIN_INSTALL_TEST:-}" ]]; then
    ok "TINTIN_INSTALL_TEST: ساخت یونیت systemd رد شد"
    chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR" 2>/dev/null || true
    return 0
  fi
  have systemctl || die "systemctl پیدا نشد؛ با --docker یا --help اجرا کنید."
  local unit="/etc/systemd/system/tintin-bot.service"
  cat > "$unit" <<EOF
[Unit]
Description=TinTin VPN Telegram Bot
Documentation=https://github.com/Dark-Sky07/Tin-Tin
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$INSTALL_DIR
EnvironmentFile=$INSTALL_DIR/.env
Environment=PYTHONUNBUFFERED=1
Environment=TZ=Asia/Tehran
ExecStart=$INSTALL_DIR/.venv/bin/python -m app.main
Restart=always
RestartSec=5
TimeoutStopSec=30
KillSignal=SIGTERM

NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
ReadWritePaths=$INSTALL_DIR
UMask=0077

LimitNOFILE=8192
MemoryMax=1G

[Install]
WantedBy=multi-user.target
EOF
  chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR"
  chmod 600 "$INSTALL_DIR/.env" "$INSTALL_DIR/.backup-password" 2>/dev/null || true
  systemctl daemon-reload
  systemctl enable tintin-bot >/dev/null 2>&1
  systemctl restart tintin-bot
  sleep 3
  if systemctl is-active --quiet tintin-bot; then
    ok "سرویس فعال و در حال اجراست"
  else
    warn "سرویس بالا نیامد؛ لاگ زیر را بخوانید:"
    journalctl -u tintin-bot -n 30 --no-pager || true
  fi
}

install_docker_stack() {
  step "راه‌اندازی با Docker Compose"
  chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR" 2>/dev/null || true
  mkdir -p "$INSTALL_DIR/data" "$INSTALL_DIR/backups" "$INSTALL_DIR/.secrets"
  chmod 700 "$INSTALL_DIR/.secrets"
  local compose_cmd="docker compose"
  docker compose version >/dev/null 2>&1 || compose_cmd="docker-compose"
  ( cd "$INSTALL_DIR" && $compose_cmd up -d --build )
  sleep 5
  ( cd "$INSTALL_DIR" && $compose_cmd ps )
  ok "کانتینر راه‌اندازی شد"
}

# ─────────────────────────────────────────── 8. summary ──────────────────────────────────────────
summary() {
  local mode_line
  if [[ "$MODE" == "docker" ]]; then mode_line="docker compose -f $INSTALL_DIR/docker-compose.yml logs -f bot"
  else mode_line="journalctl -u tintin-bot -f"; fi
  local ip; ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
  ip="${ip:-127.0.0.1}"
  cat <<EOF

${BOLD}${GREEN}════════════════════════════════════════════════════════════════${RESET}
${BOLD}${GREEN}  ✅  نصب کامل شد — TinTin VPN Bot${RESET}
${BOLD}${GREEN}════════════════════════════════════════════════════════════════${RESET}

  📁 مسیر نصب         ${BOLD}$INSTALL_DIR${RESET}
  🌐 آدرس سرور        http://$ip:8080  (healthz)
  👤 کاربر سرویس      $SERVICE_USER
  🗄  دیتابیس          $INSTALL_DIR/tintin.db
  💾 بکاپ‌ها           $INSTALL_DIR/backups
  🔐 رازها            $INSTALL_DIR/.secrets

  ${BOLD}دستورهای روزمره${RESET}
    لاگ زنده        ${BOLD}$mode_line${RESET}
    وضعیت           systemctl status tintin-bot
    ری‌استارت       systemctl restart tintin-bot
    گزارش سلامت     cd $INSTALL_DIR && .venv/bin/python -m app.tools.doctor
    بکاپ دستی       cd $INSTALL_DIR && .venv/bin/python -m app.services.backup 2>/dev/null || \\
                    .venv/bin/python -c "from app.services.backup import write_encrypted_backup; from pathlib import Path; print(write_encrypted_backup(Path('backups')))"

  ${BOLD}گام بعدی${RESET}
    1) در تلگرام ربات را باز کنید و /start بزنید
    2) با /adm وارد کنسول مدیریت شوید
    3) 🖥 پنل‌ها → افزودن پنل   و   💳 درگاه‌ها → تنظیم کلید
    4) یا 🩺 سلامت و عیب‌یابی سیستم را بزنید تا هر نقصی فهرست شود

EOF
  if [[ -n "${PUBLIC_URL:-}" ]]; then
    info "Callback درگاه‌ها: ${PUBLIC_URL%/}/callback/<gateway>  (HTTPS + پورت باز لازم است)"
  else
    warn "PUBLIC_BASE_URL خالی است → تأیید خودکار پرداخت آنلاین کار نمی‌کند (بعداً در .env تنظیم کنید)"
  fi
  if [[ -n "${BACKUP_PASS_GENERATED:-}" ]]; then
    cat <<EOF

  ${BOLD}${YELLOW}⚠  رمز بکاپ (BACKUP_PASSWORD) — همین حالا ذخیره کنید:${RESET}
      ${BOLD}${BACKUP_PASS_GENERATED}${RESET}
      بدون این رمز، فایل‌های .tntbak قابل بازیابی نیستند.
      (همین مقدار در $INSTALL_DIR/.backup-password با دسترسی 600 هم هست)

EOF
  fi
  printf '  %sگزارش کامل نصب: %s%s\n\n' "$DIM" "$log_file" "$RESET"
}

# ─────────────────────────────────────────── uninstall ──────────────────────────────────────────
do_uninstall() {
  step "حذف سرویس"
  if [[ -f /etc/systemd/system/tintin-bot.service ]]; then
    systemctl disable --now tintin-bot >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/tintin-bot.service
    systemctl daemon-reload
    ok "سرویس systemd حذف شد"
  fi
  if have docker && [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
    ( cd "$INSTALL_DIR" && { docker compose down 2>/dev/null || docker-compose down 2>/dev/null; } ) || true
    ok "کانتینرها متوقف شدند"
  fi
  if [[ $PURGE -eq 1 ]]; then
    confirm "همهٔ داده‌ها در $INSTALL_DIR (دیتابیس، بکاپ، کلیدها) حذف شود؟" \
      || die "لغو شد (داده‌ها دست‌نخورده ماندند). برای حذف: --uninstall --purge -y"
    rm -rf "$INSTALL_DIR"
    ok "پوشهٔ نصب به‌طور کامل حذف شد"
    id "$SERVICE_USER" >/dev/null 2>&1 && { userdel -r "$SERVICE_USER" 2>/dev/null || true; ok "کاربر سرویس حذف شد"; }
  else
    warn "داده‌ها دست‌نخورده ماندند: $INSTALL_DIR (برای حذف کامل: --purge)"
  fi
  exit 0
}

# ─────────────────────────────────────────── main ───────────────────────────────────────────────
banner() {
  cat <<EOF
${BOLD}${BLUE}
  ┌───────────────────────────────────────────────────────────────┐
  │        TinTin VPN Bot — نصب‌کنندهٔ خودکار                      │
  │        نصب همهٔ پیش‌نیازها، پیکربندی و راه‌اندازی سرویس       │
  └───────────────────────────────────────────────────────────────┘${RESET}
EOF
}

main() {
  banner
  step "شناسایی سیستم‌عامل"
  detect_os
  ok "توزیع: ${OS_NAME:-$OS_ID} | مدیر بسته: $PKG | حالت: $MODE"

  if [[ $UNINSTALL -eq 1 ]]; then do_uninstall; fi

  if [[ $SKIP_PACKAGES -eq 0 ]]; then
    step "نصب پیش‌نیازهای سیستمی"
    # shellcheck disable=SC2046  # intentionally a word list
    install_packages $(base_packages)
    ok "پیش‌نیازهای پایه نصب شدند"
  else
    warn "--skip-packages: مدیر بسته دست‌کاری نشد"
  fi

  step "آماده‌سازی پایتون"
  ensure_python
  if [[ "$MODE" == "systemd" ]]; then
    ensure_venv_module; ensure_pip
  fi

  step "آماده‌سازی کاربر و پوشهٔ نصب"
  ensure_user
  locate_sources
  mkdir -p "$INSTALL_DIR" "$INSTALL_DIR/backups" "$INSTALL_DIR/.secrets"
  chmod 700 "$INSTALL_DIR/.secrets"
  sync_files
  if [[ "$MODE" == "systemd" ]]; then ok "پوشهٔ نصب: $INSTALL_DIR"; else ok "پوشهٔ استقرار: $INSTALL_DIR"; fi

  if [[ "$MODE" == "docker" ]]; then
    setup_docker_mode
  else
    step "ساخت محیط پایتون و نصب وابستگی‌ها"
    setup_venv
  fi

  setup_env

  if [[ "$MODE" == "systemd" ]]; then
    run_migrations
    run_doctor
    install_systemd_unit
  else
    install_docker_stack
    info "برای گزارش سلامت داخل کانتینر:"
    info "docker compose -f $INSTALL_DIR/docker-compose.yml exec bot python -m app.tools.doctor"
  fi

  summary
}

main "$@"
