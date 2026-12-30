#!/bin/sh
# Backup diário do banco em ./backups (serviço "backup" do docker-compose).
# Uso manual: docker compose exec backup sh /backup.sh now
set -eu

DIR=/backups
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

dump() {
  name="job_finder_$(date -u +%Y-%m-%d_%H%M).dump"
  # grava num temporário: um backup pela metade nunca fica com nome de backup
  if pg_dump --format=custom --file="$DIR/.parcial.dump"; then
    mv "$DIR/.parcial.dump" "$DIR/$name"
    echo "backup: $name ($(du -h "$DIR/$name" | cut -f1))"
  else
    rm -f "$DIR/.parcial.dump"
    echo "backup: pg_dump falhou" >&2
    return 1
  fi
  # só apaga backups deste script, mais velhos que o prazo
  find "$DIR" -maxdepth 1 -name 'job_finder_*.dump' -mtime +"$KEEP_DAYS" -print -delete
}

if ! touch "$DIR/.escrita" 2>/dev/null; then
  echo "backup: sem permissão para gravar em ./backups (dono deve ser o UID $(id -u))" >&2
  exit 1
fi
rm -f "$DIR/.escrita"

if [ "${1:-}" = "now" ]; then
  dump
  exit
fi

# como processo principal do container, o sh ignora o SIGTERM sem isto
trap 'exit 0' TERM INT
echo "backup: um por dia, guardando os últimos $KEEP_DAYS dias"
while true; do
  # o primeiro do dia sai assim que possível; depois confere de hora em hora
  if ! ls "$DIR"/job_finder_"$(date -u +%Y-%m-%d)"_*.dump >/dev/null 2>&1; then
    dump || true
  fi
  sleep 3600 &
  wait $!
done
