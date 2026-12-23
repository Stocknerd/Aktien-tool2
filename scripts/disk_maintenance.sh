#!/usr/bin/env bash
# Controlled disk maintenance & capacity monitoring for aktien-tool2 on Lightsail.
# Only targets confirmed regenerable cache/temp directories:
#   - /home/ubuntu/aktien-tool2/static/generated  (>24h regular files, or 0-byte files >10m)
#   - /home/ubuntu/aktien-tool2/static/temp_social (>7d regular files or 0-byte >10m, keeps blog_header_sq.png)
#   - /home/ubuntu/aktien-tool2/output            (>24h regular files)
# Protected directories (NEVER touched): manual_uploads, /home/ubuntu/backups, static/logos, static/fonts.

set -euo pipefail

APP_ROOT="/home/ubuntu/aktien-tool2"
GEN_DIR="${APP_ROOT}/static/generated"
SOC_DIR="${APP_ROOT}/static/temp_social"
OUT_DIR="${APP_ROOT}/output"
LOG_DIR="${APP_ROOT}/logs"

CLEANUP_LOG="${CLEANUP_LOG:-${LOG_DIR}/disk_cleanup.log}"
ALERT_LOG="${ALERT_LOG:-${LOG_DIR}/disk_capacity_alert.log}"
WARN_PCT="${WARN_PCT:-80}"
CRIT_PCT="${CRIT_PCT:-90}"
INODE_WARN_PCT="${INODE_WARN_PCT:-85}"

MODE="dry-run"
DRY_EXPLICIT=0
CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --apply)      MODE="apply" ;;
    --dry-run)    MODE="dry-run"; DRY_EXPLICIT=1 ;;
    --check-only) CHECK_ONLY=1 ;;
    *)
      echo "Usage: $0 [--dry-run|--apply] [--check-only]" >&2
      exit 2
      ;;
  esac
done

mkdir -p "$LOG_DIR"

# Trim logs if larger than 5 MiB so monitoring logs never exhaust disk space
trim_log_if_large() {
  local f="$1"
  if [ -f "$f" ]; then
    local sz
    sz="$(wc -c < "$f" 2>/dev/null || echo 0)"
    if [ "$sz" -gt 5242880 ]; then
      tail -n 2000 "$f" > "${f}.tmp" && mv "${f}.tmp" "$f"
    fi
  fi
}
trim_log_if_large "$CLEANUP_LOG"
trim_log_if_large "$ALERT_LOG"

ts_utc="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

read -r df_size df_used df_avail df_pct <<< "$(df -BG / | awk 'NR==2 {gsub("%","",$5); print $2, $3, $4, $5}')"
read -r in_used in_free in_pct <<< "$(df -i / | awk 'NR==2 {gsub("%","",$5); print $3, $4, $5}')"

log_line() {
  local msg="$1"
  printf '%s\n' "$msg"
  printf '%s\n' "$msg" >> "$CLEANUP_LOG"
}

alert_msg=""
alert_level="OK"
if [ "$df_pct" -ge "$CRIT_PCT" ]; then
  alert_level="CRITICAL"
  alert_msg="[${ts_utc}] [${alert_level}] Root disk usage ${df_pct}% >= ${CRIT_PCT}% (used=${df_used}, avail=${df_avail}, inodes=${in_pct}%)"
elif [ "$df_pct" -ge "$WARN_PCT" ] || [ "$in_pct" -ge "$INODE_WARN_PCT" ]; then
  alert_level="WARNING"
  alert_msg="[${ts_utc}] [${alert_level}] Root capacity warning disk=${df_pct}% (warn=${WARN_PCT}%) inodes=${in_pct}% (warn=${INODE_WARN_PCT}%)"
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
  log_line "[${ts_utc}] [CHECK-ONLY:${alert_level}] disk=${df_pct}% (used=${df_used}/${df_size}, avail=${df_avail}) inodes=${in_pct}%"
  if [ -n "$alert_msg" ]; then
    printf '%s\n' "$alert_msg" >&2
    if [ "$DRY_EXPLICIT" -eq 0 ]; then
      printf '%s\n' "$alert_msg" >> "$ALERT_LOG"
      if command -v logger >/dev/null 2>&1; then
        prio="user.warning"
        [ "$alert_level" = "CRITICAL" ] && prio="user.crit"
        logger -t aktien-tool-disk -p "$prio" "$alert_msg" || true
      fi
    fi
  fi
  exit 0
fi

# Hard safety guards on target directories
for d in "$GEN_DIR" "$SOC_DIR" "$OUT_DIR"; do
  if [ ! -d "$d" ] || [ -L "$d" ]; then
    log_line "[${ts_utc}] [ERROR] Refusing unsafe or missing directory: $d"
    exit 3
  fi
done

stat_and_clean() {
  local label="$1"
  local dir="$2"
  shift 2
  local find_args=("$@")

  local stats count bytes mib
  stats="$(find "$dir" -maxdepth 1 -type f "${find_args[@]}" -printf '%s\n' | awk '{c++; s+=$1} END {printf "%d %d %.2f", c+0, s+0, (s+0)/1048576}')"
  read -r count bytes mib <<< "$stats"

  if [ "$MODE" = "apply" ] && [ "$count" -gt 0 ]; then
    find "$dir" -maxdepth 1 -type f "${find_args[@]}" -delete
  fi
  log_line "[${ts_utc}] [${MODE^^}] ${label}: files=${count} bytes=${bytes} (${mib} MiB)"
}

log_line "[${ts_utc}] [${MODE^^}] START disk=${df_pct}% (${df_used}/${df_size}, avail=${df_avail}) inodes=${in_pct}%"
stat_and_clean "static/generated"   "$GEN_DIR" \( -mmin +1440 -o \( -size 0 -mmin +10 \) \)
stat_and_clean "static/temp_social" "$SOC_DIR" ! -name 'blog_header_sq.png' \( -mtime +7 -o \( -size 0 -mmin +10 \) \)
stat_and_clean "output"             "$OUT_DIR" -mtime +1

read -r after_size after_used after_avail after_pct <<< "$(df -BG / | awk 'NR==2 {gsub("%","",$5); print $2, $3, $4, $5}')"
read -r after_in_used after_in_free after_in_pct <<< "$(df -i / | awk 'NR==2 {gsub("%","",$5); print $3, $4, $5}')"

post_level="OK"
if [ "$after_pct" -ge "$CRIT_PCT" ]; then
  post_level="CRITICAL"
elif [ "$after_pct" -ge "$WARN_PCT" ] || [ "$after_in_pct" -ge "$INODE_WARN_PCT" ]; then
  post_level="WARNING"
fi

log_line "[${ts_utc}] [${MODE^^}] END status=${post_level} disk=${after_pct}% (${after_used}/${after_size}, avail=${after_avail}) inodes=${after_in_pct}%"

if [ "$post_level" != "OK" ]; then
  post_alert="[${ts_utc}] [${post_level}] Post-cleanup capacity still elevated: disk=${after_pct}% inodes=${after_in_pct}%"
  printf '%s\n' "$post_alert" >&2
  if [ "$MODE" = "apply" ]; then
    printf '%s\n' "$post_alert" >> "$ALERT_LOG"
    if command -v logger >/dev/null 2>&1; then
      prio="user.warning"
      [ "$post_level" = "CRITICAL" ] && prio="user.crit"
      logger -t aktien-tool-disk -p "$prio" "$post_alert" || true
    fi
  fi
fi
