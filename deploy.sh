#!/usr/bin/env bash
set -euo pipefail

# ===== Config (override via env or CLI VAR=...) =====
PROJECT_DIR="${PROJECT_DIR:-$(pwd)}"
BRANCH="${BRANCH:-$(git branch --show-current)}"
SERVICES="${SERVICES:-aktien-tool.service}"
REQUIREMENTS="${REQUIREMENTS:-$PROJECT_DIR/requirements.txt}"
BACKUP_ROOT="${BACKUP_ROOT:-$HOME/backups}"
VENV="$PROJECT_DIR/venv"
PY="$VENV/bin/python"

timestamp="$(date +%F-%H%M%S)"
BACKUP_DIR="$BACKUP_ROOT/monorepo-$timestamp"

echo "📦 Backup → $BACKUP_DIR"
mkdir -p "$BACKUP_DIR"
# Exclusion of heavy or unnecessary dirs
rsync -a --delete --exclude 'venv' --exclude 'backups' --exclude 'data/raw' --exclude 'output' --exclude 'cache' --exclude 'static/logos' --exclude '*.mp4' --exclude '.git' "$PROJECT_DIR/" "$BACKUP_DIR/"

echo "🔄 Git Pull ($BRANCH)"
cd "$PROJECT_DIR"
git fetch origin "$BRANCH"
git reset --hard "origin/$BRANCH"

echo "🐍 venv & deps"
if [[ ! -d "$VENV" ]]; then
  python3 -m venv "$VENV"
fi
"$PY" -m pip install --quiet --upgrade pip
if [[ -f "$REQUIREMENTS" ]]; then
  "$PY" -m pip install --quiet --upgrade -r "$REQUIREMENTS"
fi

echo "📁 Verzeichnisse sicherstellen"
mkdir -p "$PROJECT_DIR/static/generated"
mkdir -p "$PROJECT_DIR/static/temp_social"
mkdir -p "$PROJECT_DIR/data/raw"
mkdir -p "$PROJECT_DIR/output"
mkdir -p "$PROJECT_DIR/logs"

echo "🚀 Services neu starten:"
for SVC in $SERVICES; do
  echo "   → $SVC"
  if [[ -f "$PROJECT_DIR/configs/$SVC" ]]; then
    sudo cp "$PROJECT_DIR/configs/$SVC" "/etc/systemd/system/$SVC"
  fi
  sudo systemctl daemon-reload
  sudo systemctl restart "$SVC"
  sudo systemctl status  "$SVC" --no-pager --lines 3 || true
done

echo "🌐 Nginx Konfiguration aktualisieren"
NGINX_BACKUP_DIR="$(mktemp -d)"
declare -a NGINX_TOUCHED=()

backup_and_install_nginx_config() {
  local name="$1"
  local src="$2"
  local available="/etc/nginx/sites-available/$name"
  local enabled="/etc/nginx/sites-enabled/$name"
  NGINX_TOUCHED+=("$name")
  if [[ -f "$available" ]]; then
    sudo cp -a "$available" "$NGINX_BACKUP_DIR/${name}.available"
  fi
  if [[ -L "$enabled" || -e "$enabled" ]]; then
    echo "1" > "$NGINX_BACKUP_DIR/${name}.was_enabled"
  else
    echo "0" > "$NGINX_BACKUP_DIR/${name}.was_enabled"
  fi
  sudo cp "$src" "$available"
  sudo ln -sf "$available" "$enabled"
}

restore_nginx_configs() {
  for name in "${NGINX_TOUCHED[@]}"; do
    local available="/etc/nginx/sites-available/$name"
    local enabled="/etc/nginx/sites-enabled/$name"
    if [[ -f "$NGINX_BACKUP_DIR/${name}.available" ]]; then
      sudo cp -a "$NGINX_BACKUP_DIR/${name}.available" "$available"
    else
      sudo rm -f "$available"
    fi
    if [[ -f "$NGINX_BACKUP_DIR/${name}.was_enabled" && "$(cat "$NGINX_BACKUP_DIR/${name}.was_enabled")" == "1" ]]; then
      sudo ln -sf "$available" "$enabled"
    else
      sudo rm -f "$enabled"
    fi
  done
}

nginx_changed=0
if [[ -f "$PROJECT_DIR/configs/aktien-tool.nginx" ]]; then
  backup_and_install_nginx_config "aktien-tool" "$PROJECT_DIR/configs/aktien-tool.nginx"
  nginx_changed=1
fi
if [[ -f "$PROJECT_DIR/configs/compare.nginx" ]]; then
  backup_and_install_nginx_config "compare" "$PROJECT_DIR/configs/compare.nginx"
  nginx_changed=1
fi
if [[ "$nginx_changed" -eq 1 ]]; then
  if ! sudo nginx -t; then
    restore_nginx_configs
    rm -rf "$NGINX_BACKUP_DIR"
    exit 1
  fi
  sudo systemctl reload nginx
fi
rm -rf "$NGINX_BACKUP_DIR"

echo "🛑 Redundante Services stoppen falls aktiv"
sudo systemctl stop compare-app.service || true
sudo systemctl disable compare-app.service || true

echo "🧹 Alte Backups entfernen (behalte nur die neuesten 2)"
ls -1dt "$BACKUP_ROOT"/monorepo-* 2>/dev/null | tail -n +3 | xargs -r rm -rf

echo "✅ Deploy abgeschlossen auf Branch $BRANCH"
