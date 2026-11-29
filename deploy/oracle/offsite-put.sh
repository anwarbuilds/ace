#!/usr/bin/env bash
# Copy one local backup file to the private offsite bucket, encrypted with the
# owner's public key, then check the stored copy. It never deletes anything,
# here or in the bucket, and never replaces an existing object.
#
# Usage: offsite-put.sh <file> <object-name> [Standard|Archive]
#
# Settings come from the environment (on the server, a private env file that
# backup.sh reads): OCI_BACKUP_BUCKET, ACE_OFFSITE_RECIPIENT (key fingerprint),
# ACE_OFFSITE_GNUPGHOME (holds only the public key), optional ACE_OCI (path to
# the oci CLI), ACE_OFFSITE_TMP, ACE_BACKUP_MAX_REMOTE_BYTES (bucket ceiling).
# Authentication is the server's own identity (OCI_CLI_AUTH=instance_principal).
set -euo pipefail

src="${1:?file}"
object="${2:?object name}"
tier="${3:-Standard}"
: "${OCI_BACKUP_BUCKET:?OCI_BACKUP_BUCKET is not set}"
: "${ACE_OFFSITE_RECIPIENT:?ACE_OFFSITE_RECIPIENT is not set}"
: "${ACE_OFFSITE_GNUPGHOME:?ACE_OFFSITE_GNUPGHOME is not set}"
oci="${ACE_OCI:-oci}"
export OCI_CLI_AUTH="${OCI_CLI_AUTH:-instance_principal}"
max_remote_bytes="${ACE_BACKUP_MAX_REMOTE_BYTES:-80000000000}"
case "${tier}" in Standard|Archive) ;; *) echo "offsite: unknown tier ${tier}" >&2; exit 2;; esac
[[ "${max_remote_bytes}" =~ ^[0-9]+$ ]] || { echo "offsite: ceiling is not a number" >&2; exit 2; }

src_bytes="$(stat -c %s "${src}")"
src_sha="$(nice -n 15 sha256sum < "${src}" | cut -c1-64)"

# Already there from an earlier run: same source fingerprint means nothing to do.
existing="$("${oci}" os object head --bucket-name "${OCI_BACKUP_BUCKET}" --name "${object}" 2>/dev/null || true)"
if [[ -n "${existing}" ]]; then
  stored_sha="$(printf '%s' "${existing}" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("opc-meta-source-sha256",""))')"
  if [[ "${stored_sha}" == "${src_sha}" ]]; then
    printf '{"object":"%s","result":"already_stored","source_sha256":"%s"}\n' "${object}" "${src_sha}"
    exit 0
  fi
  echo "offsite: ${object} exists with different content; not replaced" >&2
  exit 4
fi

work="$(mktemp -d "${ACE_OFFSITE_TMP:-${TMPDIR:-/tmp}}/ace-offsite.XXXXXX")"
trap 'rm -rf "${work}"' EXIT
enc="${work}/object.gpg"
GNUPGHOME="${ACE_OFFSITE_GNUPGHOME}" nice -n 15 gpg --batch --quiet --trust-model always \
  --compress-algo none --recipient "${ACE_OFFSITE_RECIPIENT}" --output "${enc}" --encrypt "${src}"
enc_bytes="$(stat -c %s "${enc}")"
enc_sha="$(nice -n 15 sha256sum < "${enc}" | cut -c1-64)"

stored_bytes="$("${oci}" os object list --bucket-name "${OCI_BACKUP_BUCKET}" --all --fields size \
  | python3 -c 'import sys,json; t=sys.stdin.read().strip(); print(sum(o.get("size") or 0 for o in (json.loads(t).get("data") or [])) if t else 0)')"
[[ "${stored_bytes}" =~ ^[0-9]+$ ]] || { echo "offsite: bucket size is not a number" >&2; exit 2; }
if (( stored_bytes + enc_bytes > max_remote_bytes )); then
  echo "offsite: bucket ceiling would be exceeded (${stored_bytes} + ${enc_bytes} > ${max_remote_bytes})" >&2
  exit 3
fi

"${oci}" os object put --bucket-name "${OCI_BACKUP_BUCKET}" --name "${object}" --file "${enc}" \
  --storage-tier "${tier}" --no-overwrite \
  --metadata "{\"source-sha256\":\"${src_sha}\",\"encrypted-sha256\":\"${enc_sha}\",\"source-bytes\":\"${src_bytes}\"}" >/dev/null

# Check what the bucket now holds against what was sent.
head="$("${oci}" os object head --bucket-name "${OCI_BACKUP_BUCKET}" --name "${object}")"
printf '%s' "${head}" | python3 -c '
import sys, json
h = json.load(sys.stdin)
want_bytes, want_enc, want_src, name = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
ok = (int(h.get("content-length", -1)) == want_bytes
      and h.get("opc-meta-encrypted-sha256") == want_enc
      and h.get("opc-meta-source-sha256") == want_src)
print(json.dumps({"object": name, "result": "stored" if ok else "MISMATCH", "encrypted_bytes": want_bytes,
                  "source_sha256": want_src, "tier": h.get("storage-tier") or h.get("opc-storage-tier") or "Standard"}))
sys.exit(0 if ok else 5)
' "${enc_bytes}" "${enc_sha}" "${src_sha}" "${object}"
