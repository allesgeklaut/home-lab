#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C
daily=7 weekly=4 monthly=6 dry=0 dirs=()
die() { echo "rotate.sh: $*" >&2; exit 2; }
while (($#)); do
    case $1 in
        --daily|--weekly|--monthly)
            [[ ${2-} =~ ^[0-9]+$ ]] || die "$1 needs a number"
            declare "${1#--}=$((10#$2))"; shift 2 ;;
        --dry-run) dry=1; shift ;;
        -*) die "unknown option $1" ;;
        *) dirs+=("$1"); shift ;;
    esac
done
((${#dirs[@]} == 1)) || die "exactly one directory"
[[ -n ${dirs[0]} && -d ${dirs[0]} ]] || die "not a directory: ${dirs[0]}"
dir=$(cd -- "${dirs[0]}" && pwd -P)

files=()
for path in "${dir:?}"/backup-*.tar.gz; do
    name=${path##*/}
    [[ -f $path && ! -L $path && $name =~ ^backup-[0-9]{4}-[0-9]{2}-[0-9]{2}(_[0-9]{4})?\.tar\.gz$ ]] || continue
    files+=("$name")
done
((${#files[@]})) || exit 0
mapfile -t sorted < <(for name in "${files[@]}"; do
    stamp=${name#backup-}; stamp=${stamp%.tar.gz}
    [[ $stamp == *_* ]] || stamp+=_0000
    printf '%s %s\n' "$stamp" "$name"
done | sort -r)

declare -A keep=() seen_d=() seen_w=() seen_m=()
nd=0 nw=0 nm=0
for line in "${sorted[@]}"; do
    name=${line#* } day=${line:0:10}
    week=$(date -d "$day" +%G-%V)
    month=${day:0:7}
    if [[ -z ${seen_d[$day]-} ]]; then seen_d[$day]=1; if ((nd < daily)); then keep[$name]=1; nd=$((nd + 1)); fi; fi
    if [[ -z ${seen_w[$week]-} ]]; then seen_w[$week]=1; if ((nw < weekly)); then keep[$name]=1; nw=$((nw + 1)); fi; fi
    if [[ -z ${seen_m[$month]-} ]]; then seen_m[$month]=1; if ((nm < monthly)); then keep[$name]=1; nm=$((nm + 1)); fi; fi
done
for ((i = ${#sorted[@]} - 1; i >= 0; i--)); do
    name=${sorted[i]#* }
    [[ -n ${keep[$name]-} ]] && continue
    printf 'delete %s\n' "$name"
    ((dry)) || rm -f -- "${dir:?}/${name:?}"
done
