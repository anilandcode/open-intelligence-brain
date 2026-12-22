#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 || ! $1 =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Usage: bash deploy/oracle-vm/release.sh vX.Y.Z [--dry-run|--apply]" >&2
    exit 2
fi
version=$1
mode=${2:---dry-run}
case "$mode" in
    --dry-run|--apply) ;;
    *) echo "Unknown mode: $mode" >&2; exit 2 ;;
esac

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
entry=$(awk -v version="$version" '$1 == version {print $2, $3}' deploy/oracle-vm/releases.tsv)
if [[ ! $entry =~ ^([0-9a-f]{40})\ ([1-9][0-9]*)$ ]]; then
    echo "No unique release manifest entry for $version" >&2
    exit 1
fi
commit=${BASH_REMATCH[1]}
paths=${BASH_REMATCH[2]}
if ! git show "$commit:api/pyproject.toml" | grep -Fx "version = \"${version#v}\"" >/dev/null; then
    echo "Pinned commit is unavailable or its package version does not match $version" >&2
    exit 1
fi

echo "$mode: $version ($commit), expecting $paths OpenAPI paths"
if [[ $mode == --dry-run ]]; then
    git archive --format=tar "$commit" > /dev/null
    echo "Source archive verified; no SSH, build, or service changes."
    exit 0
fi

: "${ORACLE_SSH_TARGET:?set user@host}"
: "${ORACLE_SSH_KEY_FILE:?set the SSH private key file}"
: "${ORACLE_SSH_KNOWN_HOSTS_FILE:?set the pinned known_hosts file}"
google_client_id=${VITE_GOOGLE_CLIENT_ID:-}
site_url=${ORACLE_SITE_URL:-}
if [[ ! $ORACLE_SSH_TARGET =~ ^[a-z_][a-z0-9_-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*$ ||
      ! $google_client_id =~ ^[a-zA-Z0-9-]+\.apps\.googleusercontent\.com$ ]]; then
    echo "Invalid SSH target or Google OAuth client ID" >&2
    exit 2
fi
if [[ -n $site_url ]] && [[ ! $site_url =~ ^https://[a-zA-Z0-9.-]+$ ]]; then
    echo "Invalid ORACLE_SITE_URL" >&2
    exit 2
fi

tmpdir=$(mktemp -d)
source_dir="$tmpdir/source"
payload_dir="$tmpdir/payload"
mkdir -p "$source_dir" "$payload_dir"
release_ref="refs/oib-release/$version"
release_ref_created=0
cleanup() {
    status=$?
    if [[ $release_ref_created == 1 ]]; then
        git update-ref -d "$release_ref" "$commit" >/dev/null 2>&1 || status=1
    fi
    rm -rf -- "$tmpdir"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

git archive --format=tar "$commit" | tar -xf - -C "$source_dir"
(
    cd "$source_dir/web"
    unset VITE_GOOGLE_CLIENT_ID VITE_API_URL VITE_CONSOLE_URL VITE_SITE_URL
    unset VITE_SHOW_LANDING VITE_API_TOKEN
    npm ci
    if [[ -n $site_url ]]; then
        VITE_GOOGLE_CLIENT_ID="$google_client_id" VITE_SITE_URL="$site_url" npm run build
    else
        VITE_GOOGLE_CLIENT_ID="$google_client_id" npm run build
    fi
)

if git show-ref --verify --quiet "$release_ref"; then
    echo "Temporary release ref already exists: $release_ref" >&2
    exit 1
fi
git update-ref "$release_ref" "$commit"
release_ref_created=1
git bundle create "$payload_dir/release.bundle" "$release_ref"
git update-ref -d "$release_ref" "$commit"
release_ref_created=0
mv -- "$source_dir/web/dist" "$payload_dir/dist"

# macOS tar would add `._dist` metadata files, which the server refuses.
COPYFILE_DISABLE=1 tar -cf - -C "$payload_dir" release.bundle dist |
    ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=15 \
        -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$ORACLE_SSH_KNOWN_HOSTS_FILE" \
        -i "$ORACLE_SSH_KEY_FILE" -- "$ORACLE_SSH_TARGET" \
        sudo -n /usr/local/sbin/open-brain-deploy "$version" "$commit" "$paths"
