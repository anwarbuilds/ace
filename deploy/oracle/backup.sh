#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
backup_dir="${ACE_BACKUP_DIR:-${project_dir}/private-backups}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
filename="${backup_dir}/ace-${stamp}.dump.gz"
partial="${filename}.partial"

mkdir -p "${backup_dir}"
chmod 700 "${backup_dir}"
cd "${project_dir}"
trap 'rm -f "${partial}"' EXIT

docker compose -f deploy/oracle/compose.yaml exec -T postgres \
  pg_dump --format=custom --no-owner --no-acl \
  --username="${ACE_DB_USER}" "${ACE_DB_NAME}" | gzip -9 > "${partial}"
mv "${partial}" "${filename}"
chmod 600 "${filename}"

# Offsite copy: encrypted with the owner's public key, then checked in the
# bucket (offsite-put.sh). Its settings live in a private env file on the
# server. A failed copy keeps the local backup and makes this job fail visibly.
offsite_env="${ACE_OFFSITE_ENV:-${HOME:-/home/ubuntu}/ace-tools/offsite.env}"
if [[ -r "${offsite_env}" ]]; then
  set -a
  # shellcheck disable=SC1090
  . "${offsite_env}"
  set +a
fi
offsite_failed=0
if [[ -n "${OCI_BACKUP_BUCKET:-}" ]]; then
  if ! "${project_dir}/deploy/oracle/offsite-put.sh" "${filename}" "nightly/$(basename "${filename}").gpg" Standard; then
    offsite_failed=1
    printf 'offsite copy failed; the local backup is kept\n' >&2
  fi
fi

# Only the nightly dumps at the top level; release folders keep their own files.
find "${backup_dir}" -maxdepth 1 -type f -name 'ace-*.dump.gz' -mtime +14 -delete
trap - EXIT
printf 'backup written: %s\n' "${filename}"
exit "${offsite_failed}"
