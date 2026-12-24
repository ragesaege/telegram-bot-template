#!/bin/sh
# Резервные копии. Крутится отдельным контейнером и раз в сутки снимает
# копию. Разовая, по просьбе ops/server.sh: backup.sh once
#
# В КОПИИ (backups/tgbot-ДАТА-ПОВОД.tar.gz)
#   db.sql.gz   вся база: люди, оплаты, тексты, картинки, файлы тарифов и
#               подключения в зашифрованном виде;
#   info        версия программы и адрес уведомлений ЮKassa: он вписан в её
#               кабинете и после восстановления должен остаться прежним.
#
# Ключа шифрования (secrets/master.key) здесь нет намеренно: украденная
# копия без него не выдаст ни токена бота, ни ключей оплаты. Храните его
# отдельно от копий.
#
# Копии лежат на том же диске, что и база. От удалённого по ошибке тарифа
# это спасает, от гибели сервера нет: иногда забирайте файл к себе.

set -eu
umask 077

DIR=${BACKUP_DIR:-/backups}
KEEP_DAYS=${BACKUP_KEEP_DAYS:-14}
EVERY=${BACKUP_EVERY_SECONDS:-86400}
export PGHOST="${POSTGRES_HOST:-postgres}" PGUSER="$POSTGRES_USER" PGDATABASE="$POSTGRES_DB"

log() { echo "$(date '+%d.%m %H:%M:%S') │ backup │ $1"; }

make_backup() {
    label=$1
    target="$DIR/tgbot-$(date '+%Y%m%d-%H%M%S')-$label.tar.gz"
    work=$(mktemp -d "$DIR/.work.XXXXXX")

    # Сжимает сам pg_dump: через «pg_dump | gzip» виден только успех gzip, и
    # оборванная выгрузка сошла бы за готовую копию. Имя с расширением файл
    # получает последним, поэтому половина копии копией не притворится.
    if pg_dump --no-owner --no-privileges -Z 6 -f "$work/db.sql.gz" &&
        gzip -t "$work/db.sql.gz" &&
        revision=$(psql -qtAc 'select version_num from alembic_version') &&
        printf 'VERSION=%s\nREVISION=%s\nYOOKASSA_WEBHOOK_SECRET=%s\n' \
            "${BACKUP_VERSION:-${APP_VERSION:-}}" "$revision" "${YOOKASSA_WEBHOOK_SECRET:-}" > "$work/info" &&
        tar -czf "$work/ready" -C "$work" db.sql.gz info; then
        mv "$work/ready" "$target"
        rm -rf "${work:?}"
        log "снята копия: $(basename "$target") ($(du -h "$target" | cut -f1))"
    else
        rm -rf "${work:?}"
        log "ОШИБКА: копия не снята"
        return 1
    fi

    # Старые убираем, иначе на маленьком сервере кончится диск
    find "$DIR" -maxdepth 1 -name 'tgbot-*.tar.gz' -mtime "+$KEEP_DAYS" -print -delete |
        while read -r old; do log "удалена старая: $(basename "$old")"; done
}

if [ "${1:-}" = once ]; then
    make_backup "${BACKUP_LABEL:-manual}"
    exit
fi

# Первая копия сразу: если что-то настроено неверно, узнать лучше сейчас.
# sleep в фоне и wait — чтобы контейнер останавливался без задержки.
trap 'exit 0' TERM INT
log "запуск: копия раз в $EVERY с, хранение $KEEP_DAYS дней"
while true; do
    # Остатки копии, оборванной перезагрузкой: сами по себе они не исчезнут
    find "$DIR" -maxdepth 1 -name '.work.*' -mmin +120 -exec rm -rf {} +
    make_backup daily || true
    sleep "$EVERY" &
    wait $!
done
