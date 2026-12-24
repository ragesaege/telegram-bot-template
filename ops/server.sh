#!/usr/bin/env bash
# Всё, что делают с ботом на сервере: установка, обновление, откат, копии.
#
#   ops/server.sh check [--domain panel.example.ru]   только посмотреть
#   ops/server.sh install --domain … --email … --owner 123456789 [--relay https://…]
#   ops/server.sh status                              всё ли работает
#   ops/server.sh last                                чем кончилась последняя операция
#   ops/server.sh logs [bot|backend|admin|traefik|postgres|backup] [строк]
#   ops/server.sh update                              поставить присланную версию
#   ops/server.sh rollback                            вернуть прошлую версию
#   ops/server.sh backup                              снять копию сейчас
#   ops/server.sh restore ФАЙЛ [--key ФАЙЛ_КЛЮЧА]     восстановить из копии
#   ops/server.sh setup                               открыть на час вкладку подключения бота без входа
#   ops/server.sh owner 123456789                     вернуть доступ владельцу
#
# Любую команду можно запускать повторно: сделанное не переделывается,
# данные, пароли и ключ шифрования не меняются.
#
# Проверено на Ubuntu 24.04, 2 ядра, 2 ГБ памяти, 20 ГБ диска.
#
# Установка, обновление, откат и восстановление идут отдельно от подключения:
# если связь оборвётся, работа продолжится. Итог покажет команда last.
#
# Коды выхода: 0 — готово; 1 — ошибка, ничего не сломано; 3 — всё
# поставлено, но домен ещё не указывает на сервер: повторить install позже.
#
# Код приходит с компьютера владельца в ветку incoming (git push), поэтому
# серверу не нужен доступ к репозиторию. Подробности — в AGENTS.md.

set -Eeuo pipefail
umask 077
# Ни одна остановка не должна быть молчаливой
trap 'printf "\nОШИБКА: неожиданный сбой, ops/server.sh, строка %s\n" "$LINENO" >&2' ERR

DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ENV_FILE="$DIR/.env"
KEY_FILE="$DIR/secrets/master.key"
STATE="$DIR/state"
BACKUPS="$DIR/backups"
SELF="$DIR/ops/server.sh"
VOLUME=tgbot_tgbot-pgdata
KEEP_BUILD_CACHE=2GB

say()  { printf '%s\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
warn() { printf '  ! %s\n' "$*"; }
bad()  { printf '  ✗ %s\n' "$*"; }
step() { printf '\n— %s\n' "$*"; }
die()  { printf '\nОШИБКА: %s\n' "$*" >&2; exit 1; }

# --- Мелочи ----------------------------------------------------------------

env_get() {
    [ -f "$ENV_FILE" ] || return 0
    sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1
}

# Заменить или дописать одну строку. Через временный файл: обрыв на
# середине не должен оставить установку без паролей.
env_set() {
    local tmp="$ENV_FILE.tmp"
    [ -f "$ENV_FILE" ] || cp "$DIR/.env.example" "$ENV_FILE"
    KEY=$1 VALUE=$2 awk '
        BEGIN { key = ENVIRON["KEY"]; value = ENVIRON["VALUE"] }
        index($0, key "=") == 1 { if (!done) print key "=" value; done = 1; next }
        { print }
        END { if (!done) print key "=" value }
    ' "$ENV_FILE" > "$tmp"
    chmod 600 "$tmp"
    mv "$tmp" "$ENV_FILE"
}

env_default() { [ -n "$(env_get "$1")" ] || env_set "$1" "$2"; }

dc() { docker compose --project-directory "$DIR" --env-file "$ENV_FILE" -f "$DIR/docker-compose.yml" "$@"; }

# Папка может принадлежать обычному пользователю, а команда идёт от root.
# Работаем с git от имени хозяина: иначе он больше не сможет прислать код.
# Права обычные, а не наши строгие: эти файлы уходят в образ, и веб-сервер
# панели должен суметь их прочитать.
g() (
    umask 022
    local owner
    owner=$(stat -c %u "$DIR")
    if [ "$owner" = 0 ]; then
        git -C "$DIR" "$@"
    else
        sudo -u "#$owner" git -C "$DIR" "$@"
    fi
)

# Вывод Docker показываем, только если не получилось: в нём сотни строк
quiet() {
    local out code=0
    out=$("$@" 2>&1) || code=$?
    [ "$code" = 0 ] || tail -n 90 <<< "$out"
    return "$code"
}

version() { g rev-parse --short=12 "${1:-HEAD}"; }

need_root() { [ "$(id -u)" = 0 ] || die "Нужны права администратора: повторите команду с sudo."; }

need_installed() {
    [ -f "$ENV_FILE" ] && [ -f "$KEY_FILE" ] || die "Бот на этом сервере ещё не установлен: нужна команда install."
}

only_one() {
    mkdir -p "$STATE"
    exec 9> "$STATE/lock"
    flock -n 9 || die "Уже идёт другая операция (установка, обновление или копия). Дождитесь её конца."
}

is_domain() { [[ "$1" =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$ ]]; }

sql() { dc exec -T -e PGOPTIONS=--client-min-messages=warning postgres sh -c 'psql -v ON_ERROR_STOP=1 -qtA -U "$POSTGRES_USER" -d "${1:-$POSTGRES_DB}"' sh "${1:-}"; }

db_revision() { echo "select version_num from alembic_version" | sql 2>/dev/null | sort | paste -sd, - || true; }

# --- Проверки --------------------------------------------------------------

public_ip() {
    local ip=""
    for url in https://checkip.amazonaws.com https://api.ipify.org; do
        ip=$(curl -4 -fsS --max-time 8 "$url" 2>/dev/null | tr -d '[:space:]') || ip=""
        [[ "$ip" =~ ^[0-9]+(\.[0-9]+){3}$ ]] && { echo "$ip"; return; }
    done
    ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1
}

# Спрашиваем у открытых DNS, а не у сервера: свой мог запомнить старый ответ
lookup() {
    local answer=""
    answer=$(curl -fsS --max-time 8 -H 'accept: application/dns-json' \
        "https://cloudflare-dns.com/dns-query?name=$1&type=$2" 2>/dev/null |
        grep -oE '"data":"[^"]+"' | cut -d'"' -f4) || answer=""
    if [ -z "$answer" ]; then
        local family=ahostsv4
        [ "$2" = AAAA ] && family=ahostsv6
        answer=$(getent "$family" "$1" 2>/dev/null | awk '{print $1}') || answer=""
        [ "$2" = AAAA ] && answer=$(grep -v '^::ffff:' <<< "$answer") || true
    fi
    if [ "$2" = AAAA ]; then grep ':' <<< "$answer" || true
    else grep -E '^[0-9.]+$' <<< "$answer" || true; fi | sort -u
}

# 0 — домен ведёт сюда. Печатает, что записать, если нет.
check_domain() {
    local domain=$1 ip found six extra
    ip=$(public_ip)
    found=$(lookup "$domain" A)
    six=$(lookup "$domain" AAAA)
    extra=$(grep -vxF "$ip" <<< "$found" | grep . | paste -sd' ' -) || true
    if [ -z "$ip" ]; then
        bad "Не удалось узнать адрес этого сервера в интернете."
        return 1
    fi
    if ! grep -qxF "$ip" <<< "$found"; then
        bad "Домен $domain пока не ведёт на этот сервер${found:+ (сейчас: $(paste -sd' ' - <<< "$found"))}."
        say "      Нужна запись:  тип A   имя $domain   значение $ip"
        [ -z "$found" ] || say "      Прежнее значение замените этим."
        return 1
    fi
    if [ -n "$extra" ]; then
        bad "У домена $domain есть лишние записи A: $extra. Оставьте только $ip."
        return 1
    fi
    if [ -n "$six" ] && ! grep -qF "$(head -n 1 <<< "$six")/" <<< "$(ip -6 addr show 2>/dev/null)"; then
        bad "У домена $domain есть запись AAAA ($(paste -sd' ' - <<< "$six")), она ведёт не сюда. Удалите её."
        return 1
    fi
    ok "Домен $domain ведёт на этот сервер ($ip)"
}

port_owner() { ss -Hltnp "sport = :$1" 2>/dev/null | grep -oE '"[^"]+"' | tr -d '"' | sort -u | paste -sd' ' -; }

is_ours_running() { [ -n "$(docker ps -q --filter name=^tgbot-traefik$ 2>/dev/null)" ]; }

answers() { curl -s -o /dev/null --max-time 10 "$1"; }

# Ничего не меняет. 0 — ставить можно.
preflight() {
    local failed=0 name="" id="" mem disk others
    step "Сервер"
    [ -r /etc/os-release ] && . /etc/os-release
    name="${PRETTY_NAME:-неизвестная система}"; id="${ID:-}:${VERSION_ID:-}"
    case "$id" in
        ubuntu:24.04) ok "$name" ;;
        ubuntu:*|debian:*) warn "$name. Проверяли на Ubuntu 24.04, здесь возможны отличия." ;;
        *) bad "$name. Нужна Ubuntu 24.04: переустановите систему в панели хостинга."; failed=1 ;;
    esac
    case "$(uname -m)" in
        x86_64|aarch64) ;;
        *) bad "Процессор $(uname -m) не подходит."; failed=1 ;;
    esac
    mem=$(awk '/^MemTotal/ {print int($2/1024)}' /proc/meminfo)
    if [ "$mem" -lt 1700 ]; then bad "Памяти $mem МБ, нужно от 2 ГБ."; failed=1; else ok "Память $mem МБ"; fi
    disk=$(df -Pm "$DIR" | awk 'NR==2 {print $4}')
    if [ "$disk" -lt 6000 ] && [ ! -f "$ENV_FILE" ]; then
        bad "Свободно $disk МБ на диске, нужно от 6 ГБ."; failed=1
    elif [ "$disk" -lt 3000 ]; then
        bad "Свободно $disk МБ на диске. Для сборки нужно от 3 ГБ."; failed=1
    else ok "Свободно на диске $((disk / 1024)) ГБ"; fi

    step "Что уже есть на сервере"
    if command -v docker > /dev/null; then
        if ! docker info > /dev/null 2>&1; then
            bad "Docker установлен, но не запущен."; failed=1
        elif ! docker compose version > /dev/null 2>&1; then
            warn "Docker есть, модуля compose нет: установщик его добавит."
        else ok "Docker $(docker version -f '{{.Server.Version}}' 2>/dev/null)"; fi
        others=$(docker ps --format '{{.Names}}' 2>/dev/null | grep -v '^tgbot-' | paste -sd' ' -) || true
        [ -z "$others" ] || warn "Работают другие контейнеры, их не трогаем: $others"
    else ok "Docker ещё не установлен: установщик поставит"; fi
    for port in 80 443; do
        others=$(port_owner "$port")
        if [ -z "$others" ]; then ok "Порт $port свободен"
        elif is_ours_running; then ok "Порт $port занят нашим ботом"
        else
            bad "Порт $port занят программой «$others»: на сервере уже есть сайт. Мы его не трогаем. Нужен отдельный сервер."
            failed=1
        fi
    done

    step "Связь"
    if answers https://registry-1.docker.io/v2/; then ok "Docker Hub доступен"
    else bad "Сервер не видит Docker Hub: программы не скачаются."; failed=1; fi
    if answers https://acme-v02.api.letsencrypt.org/directory; then ok "Служба сертификатов доступна"
    else bad "Сервер не видит Let's Encrypt: сертификат не выпустить."; failed=1; fi
    if answers https://api.telegram.org/; then ok "Telegram доступен"
    else
        warn "Сервер не видит Telegram. Бот будет работать через переходник: ops/telegram-relay.js,"
        say "      его адрес передают установщику: --relay https://имя.аккаунт.workers.dev"
    fi
    return "$failed"
}

cmd_check() {
    local domain="" failed=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --domain) domain=${2:-}; shift 2 ;;
            *) die "Неизвестный параметр: $1" ;;
        esac
    done
    preflight || failed=1
    domain=${domain:-$(env_get ADMIN_DOMAIN)}
    if [ -n "$domain" ]; then
        step "Домен"
        is_domain "$domain" || die "«$domain» не похоже на домен. Пример: panel.example.ru"
        check_domain "$domain" || true
    else
        step "Домен"
        say "  Адрес этого сервера: $(public_ip)"
    fi
    say ""
    if [ "$failed" = 0 ]; then say "ИТОГ: сервер подходит."
    else say "ИТОГ: сначала исправьте то, что отмечено ✗."; exit 1; fi
}

# --- Подготовка сервера ----------------------------------------------------

apt_install() {
    export DEBIAN_FRONTEND=noninteractive
    # Сразу после заказа сервер обновляет себя сам и держит apt занятым
    apt-get -o DPkg::Lock::Timeout=300 update -qq
    apt-get -o DPkg::Lock::Timeout=300 install -y -qq --no-install-recommends "$@" > /dev/null
}

prepare_server() {
    step "Готовлю сервер"
    local missing=()
    command -v curl > /dev/null || missing+=(curl ca-certificates)
    command -v git > /dev/null || missing+=(git)
    command -v openssl > /dev/null || missing+=(openssl)
    command -v ss > /dev/null || missing+=(iproute2)
    # Из хранилища самой Ubuntu: обновляется вместе с системой и не зависит
    # от того, открывается ли с сервера сайт Docker
    command -v docker > /dev/null || missing+=(docker.io docker-compose-v2 docker-buildx)
    if command -v docker > /dev/null && ! docker compose version > /dev/null 2>&1; then
        missing+=(docker-compose-v2)
    fi
    if [ ${#missing[@]} -gt 0 ]; then
        say "  Ставлю: ${missing[*]}"
        apt_install "${missing[@]}" || die "Не удалось поставить программы. Повторите install через пару минут."
    fi
    if command -v systemctl > /dev/null && [ -d /run/systemd/system ]; then
        systemctl enable --now docker > /dev/null 2>&1 || true
    fi
    for _ in $(seq 1 30); do docker info > /dev/null 2>&1 && break; sleep 1; done
    docker info > /dev/null 2>&1 || die "Docker не запустился. Подробности: journalctl -u docker -n 50"
    ok "Docker готов"
    add_swap
}

# Сборке панели на 2 ГБ памяти нужен запас, иначе система её убьёт
add_swap() {
    local mem swap
    mem=$(awk '/^MemTotal/ {print int($2/1024)}' /proc/meminfo)
    swap=$(awk '/^SwapTotal/ {print int($2/1024)}' /proc/meminfo)
    [ "$mem" -lt 3500 ] && [ "$swap" -lt 1000 ] && [ ! -e /swapfile.tgbot ] || return 0
    if fallocate -l 2G /swapfile.tgbot && chmod 600 /swapfile.tgbot &&
        mkswap /swapfile.tgbot > /dev/null && swapon /swapfile.tgbot 2> /dev/null; then
        grep -q '^/swapfile.tgbot ' /etc/fstab || echo '/swapfile.tgbot none swap sw 0 0' >> /etc/fstab
        ok "Добавлен запас памяти на диске, 2 ГБ"
    else
        rm -f /swapfile.tgbot
        warn "Запас памяти на диске добавить не удалось, продолжаю без него"
    fi
}

have_data() { docker volume inspect "$VOLUME" > /dev/null 2>&1; }

make_secrets() {
    step "Пароли и ключ этой установки"
    # База помнит свой пароль, а подключения зашифрованы своим ключом.
    # Создать новые поверх живой базы значит потерять к ней доступ.
    if have_data; then
        [ -n "$(env_get POSTGRES_PASSWORD)" ] ||
            die "База уже есть, а файла с её паролем (.env) нет. Верните прежний .env. Новый пароль я не создаю: он не подойдёт."
        [ -s "$KEY_FILE" ] ||
            die "База уже есть, а ключа шифрования (secrets/master.key) нет. Верните сохранённый ключ. Новый я не создаю: он не прочитает подключения."
    fi
    env_default POSTGRES_PASSWORD "$(openssl rand -hex 24)"
    env_default TELEGRAM_WEBHOOK_SECRET "$(openssl rand -hex 24)"
    env_default YOOKASSA_WEBHOOK_SECRET "$(openssl rand -hex 24)"
    if [ ! -s "$KEY_FILE" ]; then
        install -d -m 700 "$DIR/secrets"
        printf 'k%s:%s\n' "$(openssl rand -hex 3)" "$(openssl rand -base64 32)" > "$KEY_FILE.tmp"
        mv "$KEY_FILE.tmp" "$KEY_FILE"
    fi
    # Программа внутри контейнера работает от пользователя 1000. Снаружи в
    # папку может зайти только администратор сервера.
    chmod 700 "$DIR/secrets"
    chown 1000 "$KEY_FILE"
    chmod 400 "$KEY_FILE"
    install -d -m 700 "$BACKUPS" "$STATE"
    ok "На месте, у этой установки они свои"
}

# --- Запуск ----------------------------------------------------------------

build() {
    # По одному: вместе две сборки не помещаются в память маленького сервера
    quiet dc --progress plain build backend && quiet dc --progress plain build admin
}

# Приём запросов из интернета включаем, только когда домен готов: каждая
# неудачная попытка выпустить сертификат приближает запрет на час.
start_all() {
    local names=(postgres backend bot admin backup)
    [ "${1:-}" = public ] && names+=(traefik)
    quiet dc up -d --no-build --remove-orphans --wait --wait-timeout 180 "${names[@]}"
}

wait_https() {
    local domain=$1
    for _ in $(seq 1 45); do
        [ "$(curl -fsS --max-time 5 --resolve "$domain:443:127.0.0.1" "https://$domain/health" 2>/dev/null)" = ok ] && return 0
        sleep 2
    done
    return 1
}

fetch_images() {
    for _ in 1 2 3; do
        quiet dc pull --quiet --ignore-buildable && return 0
        sleep 5
    done
    return 1
}

cmd_install() {
    local domain="" email="" owner="" relay=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --domain) domain=${2:-}; shift 2 ;;
            --email) email=${2:-}; shift 2 ;;
            --owner) owner=${2:-}; shift 2 ;;
            --relay) relay=${2:-}; shift 2 ;;
            *) die "Неизвестный параметр: $1" ;;
        esac
    done
    need_root
    domain=${domain:-$(env_get ADMIN_DOMAIN)}; domain=${domain,,}
    email=${email:-$(env_get ACME_EMAIL)}
    owner=${owner:-$(env_get OWNER_IDS)}; owner=${owner// /}
    relay=${relay%/}
    is_domain "$domain" || die "Нужен домен панели: --domain panel.example.ru"
    [[ "$email" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] || die "Нужна почта для сертификата: --email имя@example.ru"
    [[ "$owner" =~ ^[1-9][0-9]{3,14}(,[1-9][0-9]{3,14})*$ ]] ||
        die "Нужен Telegram ID владельца, это число: --owner 123456789. Узнать его можно у бота @userinfobot."
    [ -z "$relay" ] || [[ "$relay" =~ ^https://[a-z0-9.-]+$ ]] || die "Адрес переходника должен быть вида https://имя.аккаунт.workers.dev"
    only_one

    preflight || die "Сервер пока не готов. Исправьте то, что отмечено ✗, и повторите. Ничего не изменено."
    prepare_server
    make_secrets
    env_set ADMIN_DOMAIN "$domain"
    env_set ADMIN_PUBLIC_URL "https://$domain"
    env_set ACME_EMAIL "$email"
    env_set OWNER_IDS "$owner"
    [ -z "$relay" ] || env_set TELEGRAM_API_URL "$relay"
    env_set APP_VERSION "$(version)"

    step "Собираю программу. На маленьком сервере это 5–10 минут"
    fetch_images || die "Не скачались готовые части. Проверьте связь и повторите install."
    build || die "Сборка не удалась. Причина выше. Можно повторить install."
    ok "Собрано"

    step "Домен"
    local public=""
    check_domain "$domain" && public=public

    step "Запускаю"
    start_all "$public" || { dc ps -a; die "Что-то не запустилось. Смотрите: ops/server.sh logs backend"; }
    ok "База, панель и бот работают"
    [ -n "$(find "$BACKUPS" -name 'tgbot-*.tar.gz' -print -quit)" ] || make_backup first || warn "Первая копия не снята, повторите: ops/server.sh backup"

    if [ -z "$public" ]; then
        say ""
        say "ИТОГ: программа установлена, осталась запись домена (выше). После неё повторите install."
        exit 3
    fi
    step "Сертификат"
    wait_https "$domain" || die "Панель работает, но https://$domain не открылся. Причина: ops/server.sh logs traefik"
    ok "https://$domain открывается"
    say ""
    say "ИТОГ: установлено. Панель: https://$domain"
    dc exec -T backend python -m scripts.first_run install
}

# --- Состояние -------------------------------------------------------------

cmd_status() {
    need_installed
    local failed=0 name state domain last age disk days end
    step "Программы"
    for name in postgres backend bot admin backup traefik; do
        state=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "tgbot-$name" 2>/dev/null) || state="нет"
        case "$state" in
            "running healthy"|"running ") ok "$name" ;;
            "running starting") warn "$name ещё запускается" ;;
            *) bad "$name: $state"; failed=1 ;;
        esac
    done
    ok "Версия $(version)"

    step "Адрес"
    domain=$(env_get ADMIN_DOMAIN)
    if [ "$(curl -fsS --max-time 8 --resolve "$domain:443:127.0.0.1" "https://$domain/health" 2>/dev/null)" = ok ]; then
        end=$(echo | timeout 8 openssl s_client -connect 127.0.0.1:443 -servername "$domain" 2>/dev/null |
            openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2) || end=""
        days=$(( ($(date -d "${end:-now}" +%s) - $(date +%s)) / 86400 ))
        if [ "$days" -ge 14 ]; then ok "https://$domain открывается, сертификат ещё $days дн."
        else bad "Сертификат кончается через $days дн. и не продлился: ops/server.sh logs traefik"; failed=1; fi
    else bad "https://$domain не открывается"; check_domain "$domain" || true; failed=1; fi

    step "Подключения"
    dc exec -T backend python -m scripts.state || failed=1

    step "Запас"
    last=$(find "$BACKUPS" -name 'tgbot-*.tar.gz' -printf '%T@ %f\n' 2>/dev/null | sort -n | tail -n 1)
    age=$(( ($(date +%s) - $(cut -d. -f1 <<< "${last:-0.}")) / 3600 ))
    if [ -z "$last" ]; then bad "Резервных копий нет"; failed=1
    elif [ "$age" -gt 48 ]; then bad "Последняя копия снята $age ч назад: ops/server.sh logs backup"; failed=1
    else ok "Последняя копия: ${last#* }, $age ч назад"; fi
    disk=$(df -Pm "$DIR" | awk 'NR==2 {print $4}')
    if [ "$disk" -lt 2000 ]; then bad "На диске осталось $disk МБ"; failed=1; else ok "Свободно на диске $((disk / 1024)) ГБ"; fi

    say ""
    if [ "$failed" = 0 ]; then say "ИТОГ: всё работает."; else say "ИТОГ: есть неполадки, они отмечены ✗."; exit 1; fi
}

cmd_logs() {
    need_installed
    local name=${1:-backend} lines=${2:-100}
    [[ "$lines" =~ ^[0-9]+$ ]] || die "Число строк: ops/server.sh logs $name 200"
    # Приложение чистит свои записи само. Здесь второй слой: пароли из .env
    # и токены могли попасть в журналы базы и веб-сервера.
    local script="" key value
    for key in POSTGRES_PASSWORD TELEGRAM_WEBHOOK_SECRET YOOKASSA_WEBHOOK_SECRET; do
        value=$(env_get "$key")
        [ -z "$value" ] || script+="s/$value/***/g;"
    done
    dc logs --no-color --no-log-prefix --tail "$lines" "$name" 2>&1 |
        sed -E "${script}s/[0-9]{6,}:[A-Za-z0-9_-]{30,}/***/g"
}

# --- Копии -----------------------------------------------------------------

make_backup() {
    dc run --rm --no-deps -T -e BACKUP_LABEL="${1:-manual}" -e BACKUP_VERSION="${2:-$(env_get APP_VERSION)}" \
        backup once
}

last_backup() { find "$BACKUPS" -name "tgbot-*-$1.tar.gz" -printf '%T@ %p\n' | sort -n | tail -n 1 | cut -d' ' -f2-; }

cmd_backup() {
    need_root; need_installed; only_one
    make_backup manual || die "Копия не снята."
    say "Файл: $(last_backup manual)"
    say "Ключ шифрования в копию не входит. Он лежит в $KEY_FILE, храните его отдельно от копий."
}

# Разложить копию в отдельную базу и подменить ею рабочую. Испорченный
# файл обнаружится до подмены, и прежние данные останутся на месте.
load_dump() {
    local folder=$1
    printf '%s\n' 'drop database if exists tgbot_restore with (force);' 'create database tgbot_restore;' | sql postgres || return 1
    if ! gunzip -c "$folder/db.sql.gz" |
        dc exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -q -1 -U "$POSTGRES_USER" -d tgbot_restore' > /dev/null; then
        echo 'drop database if exists tgbot_restore with (force);' | sql postgres || true
        return 1
    fi
    local db
    db=$(env_get POSTGRES_DB); db=${db:-tgbot}
    printf '%s\n' "drop database if exists \"${db}_old\" with (force);" \
        "alter database \"$db\" rename to \"${db}_old\";" \
        "alter database tgbot_restore rename to \"$db\";" \
        "drop database \"${db}_old\" with (force);" | sql postgres
}

unpack() {
    local folder
    folder=$(mktemp -d "$STATE/restore.XXXXXX")
    # Только ожидаемые имена: файл мог прийти откуда угодно
    if ! tar -xzf "$1" -C "$folder" db.sql.gz info 2>/dev/null || ! gzip -t "$folder/db.sql.gz" 2>/dev/null; then
        rm -rf "${folder:?}"
        return 1
    fi
    echo "$folder"
}

info_get() { sed -n "s/^$2=//p" "$1/info" | tail -n 1; }

cmd_restore() {
    local file=${1:-} key="" folder saved
    [ -n "$file" ] && [ -f "$file" ] || die "Укажите файл копии: ops/server.sh restore backups/tgbot-….tar.gz"
    shift
    while [ $# -gt 0 ]; do
        case "$1" in
            --key) key=${2:-}; shift 2 ;;
            *) die "Неизвестный параметр: $1" ;;
        esac
    done
    need_root; need_installed; only_one
    [ -z "$key" ] || [ -s "$key" ] || die "Файл ключа не найден: $key"
    folder=$(unpack "$file") || die "Это не копия бота или файл повреждён. Ничего не изменено."

    # Копия из более новой версии не заработает со старой программой
    if ! dc run --rm --no-deps -T backend alembic show "$(info_get "$folder" REVISION)" > /dev/null 2>&1; then
        rm -rf "${folder:?}"
        die "Копия снята в другой версии программы ($(info_get "$folder" VERSION)). Сначала поставьте её или более новую. Ничего не изменено."
    fi

    step "Сохраняю то, что есть сейчас"
    make_backup before-restore || { rm -rf "${folder:?}"; die "Не удалось сохранить нынешние данные, поэтому не продолжаю."; }

    step "Восстанавливаю"
    dc stop bot backend > /dev/null 2>&1
    if ! load_dump "$folder"; then
        rm -rf "${folder:?}"
        dc up -d --no-build backend bot > /dev/null 2>&1
        die "Копия не прочиталась. Прежние данные на месте, бот снова запущен."
    fi
    if [ -n "$key" ]; then
        # Прежний ключ не выбрасываем: им могли зашифровать копии этой установки
        cp "$KEY_FILE" "$STATE/master.key.$(date +%Y%m%d-%H%M%S)"
        install -m 400 -o 1000 "$key" "$KEY_FILE.new"
        mv "$KEY_FILE.new" "$KEY_FILE"
    fi
    # Этот адрес вписан в кабинете ЮKassa: с новым уведомления перестали бы приходить
    saved=$(info_get "$folder" YOOKASSA_WEBHOOK_SECRET)
    [ -z "$saved" ] || env_set YOOKASSA_WEBHOOK_SECRET "$saved"
    rm -rf "${folder:?}"
    quiet dc up -d --no-build --force-recreate --wait --wait-timeout 180 backend bot admin ||
        die "Данные восстановлены, но программа не поднялась: ops/server.sh logs backend"
    ok "Данные восстановлены"

    if dc exec -T backend python -m scripts.secrets_key check > /dev/null 2>&1; then
        ok "Сохранённые подключения читаются"
    else
        warn "Подключения зашифрованы другим ключом. Повторите команду с --key и сохранённым файлом"
        say "      master.key от прежней установки. Если его нет, введите ключи заново."
    fi
    say ""
    say "ИТОГ: восстановлено. То, что было до этого: $(last_backup before-restore)"
}

# --- Обновление и откат ----------------------------------------------------

images_exist() {
    docker image inspect "tgbot-backend:$1" "tgbot-admin:$1" > /dev/null 2>&1
}

# Рабочая папка и образы — на указанную версию
switch_to() {
    g checkout -q -B main "$1" && env_set APP_VERSION "$(version "$1")"
}

schema_heads() { dc run --rm --no-deps -T backend alembic heads 2>/dev/null | awk 'NF {print $1}' | sort | paste -sd, -; }

clean_images() {
    local image
    docker images --format '{{.Repository}}:{{.Tag}}' | while read -r image; do
        case "$image" in
            *":$1"|*":$2") ;;
            tgbot-backend:*|tgbot-admin:*) docker image rm "$image" > /dev/null 2>&1 || true ;;
        esac
    done
    docker builder prune -f --keep-storage "$KEEP_BUILD_CACHE" > /dev/null 2>&1 || true
}

healthy() {
    local public=""
    is_ours_running && public=public
    start_all "$public" || return 1
    # Бот мог запуститься и упасть через пару секунд
    local before
    before=$(docker inspect -f '{{.RestartCount}}' tgbot-bot 2>/dev/null)
    sleep 5
    [ "$(docker inspect -f '{{.State.Status}}{{.RestartCount}}' tgbot-bot 2>/dev/null)" = "running$before" ]
}

cmd_update() {
    local old new revision folder
    need_root; need_installed; only_one
    g rev-parse -q --verify incoming > /dev/null || die "Новая версия ещё не прислана: git push … HEAD:refs/heads/incoming"
    old=$(g rev-parse HEAD); new=$(g rev-parse incoming)
    if [ "$old" = "$new" ] && [ "$(env_get APP_VERSION)" = "$(version)" ]; then
        healthy || die "Эта версия уже стоит, но не запускается: ops/server.sh logs backend"
        say "Эта версия уже стоит ($(version)) и работает."
        return 0
    fi

    step "Проверяю"
    if [ -n "$(g status --porcelain)" ]; then
        g status --short
        die "На сервере меняли файлы программы (список выше). Обновление их стёрло бы, поэтому остановлено. Перенесите эти правки в проект на компьютере и повторите."
    fi
    if ! g merge-base --is-ancestor "$old" "$new"; then
        g log --oneline -n 20 "$new..$old"
        die "В присланной версии нет изменений, которые уже стоят на сервере (список выше). Обновление их потеряло бы, поэтому остановлено. Объедините их в проекте на компьютере и повторите."
    fi
    [ "$(df -Pm "$DIR" | awk 'NR==2 {print $4}')" -ge 3000 ] || die "Для сборки нужно 3 ГБ свободного места."
    ok "Доработки сохранятся: новая версия их содержит"

    step "Собираю новую версию. Бот пока работает на прежней"
    old=$(version "$old"); new=$(version "$new")
    switch_to "$new"
    if ! { fetch_images && build && [ "$(schema_heads | tr ',' '\n' | grep -c .)" = 1 ]; }; then
        switch_to "$old"
        die "Новая версия не собралась, причина выше. Бот всё это время работал и работает на прежней."
    fi
    ok "Собрано"

    # С этого места и до запуска никто не пишет в базу, поэтому возврат к
    # копии ничего не теряет. Сообщения подписчиков Telegram придержит.
    step "Переключаю, бот помолчит около минуты"
    dc stop bot backend > /dev/null 2>&1
    revision=$(db_revision)
    if ! make_backup before-update "$old"; then
        switch_to "$old"; healthy || true
        die "Копия перед обновлением не снята, поэтому обновление отменено. Бот работает на прежней версии."
    fi
    if healthy; then
        printf 'VERSION=%s\nREVISION=%s\n' "$old" "$revision" > "$STATE/previous"
        dc restart backup > /dev/null 2>&1 || true  # его сценарий тоже мог обновиться
        clean_images "$old" "$new"
        say ""
        say "ИТОГ: обновлено, $old → $new. Если что-то не так: ops/server.sh rollback"
        return 0
    fi

    warn "Новая версия не заработала, возвращаю прежнюю"
    dc logs --no-color --tail 30 backend bot > "$STATE/failed-update.log" 2>&1 || true
    dc stop bot backend > /dev/null 2>&1 || true
    if [ "$(db_revision)" != "$revision" ]; then
        folder=$(unpack "$(last_backup before-update)") && load_dump "$folder" ||
            die "Прежние данные не вернулись сами. Копия цела: $(last_backup before-update)"
        rm -rf "${folder:?}"
    fi
    switch_to "$old"
    healthy || die "Прежняя версия тоже не поднялась: ops/server.sh logs backend. Копия: $(last_backup before-update)"
    die "Обновление не удалось, бот работает на прежней версии, данные целы. Причина: $STATE/failed-update.log"
}

cmd_rollback() {
    local now target revision
    need_root; need_installed; only_one
    [ -f "$STATE/previous" ] || die "Возвращать нечего: обновлений ещё не было или откат уже сделан."
    target=$(info_get_file "$STATE/previous" VERSION)
    revision=$(info_get_file "$STATE/previous" REVISION)
    now=$(version)
    [ "$target" != "$now" ] || die "Прошлая версия уже стоит."
    [ -z "$(g status --porcelain)" ] || die "На сервере меняли файлы программы. Сначала перенесите эти правки в проект на компьютере."
    images_exist "$target" || die "Собранной прошлой версии на сервере уже нет. Пришлите её как обычное обновление."

    step "Возвращаю версию $target"
    dc stop bot backend > /dev/null 2>&1
    make_backup before-rollback || { healthy || true; die "Копия не снята, откат отменён."; }
    # Базу приводит к прежнему виду нынешняя версия: старая не знает новых
    # таблиц. Всё, что появилось после обновления, остаётся.
    if [ "$(db_revision)" != "$revision" ] &&
        ! dc run --rm -T backend alembic downgrade "$revision" > "$STATE/rollback.log" 2>&1; then
        healthy || true
        die "База не вернулась к прежнему виду, оставлена нынешняя версия. Причина: $STATE/rollback.log"
    fi
    switch_to "$target"
    if ! healthy; then
        local folder
        dc stop bot backend > /dev/null 2>&1 || true
        folder=$(unpack "$(last_backup before-rollback)") && load_dump "$folder" && rm -rf "${folder:?}"
        switch_to "$now"; healthy || true
        die "Прошлая версия не поднялась, вернул нынешнюю."
    fi
    rm -f "$STATE/previous"
    say ""
    say "ИТОГ: работает прошлая версия, $target. Данные на месте."
}

info_get_file() { sed -n "s/^$2=//p" "$1" | tail -n 1; }

# --- Владелец --------------------------------------------------------------

# Войти в панель можно только через Telegram. Если бота ещё нет или вход
# перестал работать, владелец подключает его заново без входа.
cmd_setup() {
    need_root; need_installed
    dc exec -T backend python -m scripts.first_run open
}

cmd_owner() {
    local id=${1:-} ids
    need_root; need_installed; only_one
    [[ "$id" =~ ^[1-9][0-9]{3,14}$ ]] || die "Нужен Telegram ID, это число: ops/server.sh owner 123456789"
    ids=$(env_get OWNER_IDS)
    if [[ ",$ids," != *",$id,"* ]]; then env_set OWNER_IDS "${ids:+$ids,}$id"; fi
    dc up -d --no-build --wait --wait-timeout 180 backend bot > /dev/null 2>&1 || die "Не перезапустилось: ops/server.sh logs backend"
    say "ИТОГ: $id входит в панель владельцем. Сейчас владельцы на сервере: $(env_get OWNER_IDS)"
}

# --- Отдельно от подключения -----------------------------------------------

# Обрыв связи посреди обновления оставил бы бота выключенным, поэтому
# работа идёт своим процессом, а мы только показываем её журнал.
detached() {
    need_root
    mkdir -p "$STATE"
    flock -n "$STATE/lock" true || die "Уже идёт другая операция. Ход и итог: ops/server.sh last"
    rm -f "$STATE/last.code"
    : > "$STATE/last.log"
    TGBOT_INNER=1 setsid bash -c '
        bash "$@" > "$0/last.log" 2>&1 < /dev/null
        echo $? > "$0/last.code"
    ' "$STATE" "$SELF" "$@" &
    tail -n +1 -f --pid=$! "$STATE/last.log" 2> /dev/null || true
    wait $! 2> /dev/null || true
    exit "$(cat "$STATE/last.code" 2> /dev/null || echo 1)"
}

# Ждёт не дольше минуты: команды помощника тоже ограничены по времени
cmd_last() {
    [ -f "$STATE/last.log" ] || { say "Операций ещё не было."; return 0; }
    for _ in $(seq 1 50); do [ -f "$STATE/last.code" ] && break; sleep 1; done
    tail -n 40 "$STATE/last.log"
    say ""
    if [ ! -f "$STATE/last.code" ]; then
        if flock -n "$STATE/lock" true; then say "ПРЕРВАНО: сервер перезагрузился во время работы. Повторите команду."; exit 1; fi
        say "ЕЩЁ ИДЁТ. Повторите ops/server.sh last."
        return 0
    fi
    exit "$(cat "$STATE/last.code")"
}

# --------------------------------------------------------------------------

# Весь ход — внутри функции: update подменяет и этот файл, а bash иначе
# дочитывал бы его уже новым с середины.
main() {
    local command=${1:-}
    [ $# -eq 0 ] || shift
    case "$command" in
        install|update|rollback|restore)
            [ -n "${TGBOT_INNER:-}" ] || detached "$command" "$@"
            "cmd_$command" "$@" ;;
        check|status|last|logs|backup|setup|owner) "cmd_$command" "$@" ;;
        *) sed -n '2,/^# Любую/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; exit 2 ;;
    esac
}

main "$@"; exit
