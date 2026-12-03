#!/usr/bin/env bash

# 这个脚本有点问题，很久没用了

set -euo pipefail

if (( $# != 1 )); then
  echo "Usage: $0 INPUT.pdf" >&2
  exit 2
fi

input_pdf=$1
if [[ ! -f "$input_pdf" ]]; then
  echo "File not found: $input_pdf" >&2
  exit 1
fi

source ~/pyenvs/pdf2zh-env/bin/activate
source ~/envs/openai_daily.env

if [[ -z "${OPENAI_API_KEY:-}" ]]; then
  echo "OPENAI_API_KEY is not set" >&2
  exit 1
fi

output_dir=$(dirname -- "$input_pdf")

pdf2zh \
  "$input_pdf" \
  -li en \
  -lo zh \
  -s "openai:gpt-4.1-mini" \
  -o "$output_dir"
