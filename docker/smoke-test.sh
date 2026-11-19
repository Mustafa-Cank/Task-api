#!/usr/bin/env bash
# quick check of a running server: health, register, log in, /auth/me.
# used by CI against the docker container, works against any running server.
# usage: docker/smoke-test.sh [base url]
set -euo pipefail

base_url=${1:-http://127.0.0.1:8000}
python=${PYTHON:-python3}
# a new email every run, so it also works against a database that is not empty
email="smoke-$(date +%s)-$RANDOM@example.com"
password="smoke-test-password-1"

# prints one field of the json on stdin, without a newline
json_field() {
    "$python" -c 'import json, sys; sys.stdout.write(str(json.load(sys.stdin)[sys.argv[1]]))' "$1"
}

echo "health"
status=$(curl --fail-with-body -sS "$base_url/health" | json_field status)
[ "$status" = "ok" ]

echo "register"
registered=$(curl --fail-with-body -sS -X POST "$base_url/auth/register" \
    -H "Content-Type: application/json" \
    -d "{\"email\": \"$email\", \"password\": \"$password\"}" | json_field email)
[ "$registered" = "$email" ]

echo "login"
# the login form wants form data, the email goes in the username field
token=$(curl --fail-with-body -sS -X POST "$base_url/auth/login" \
    --data-urlencode "username=$email" \
    --data-urlencode "password=$password" | json_field access_token)
[ -n "$token" ]

echo "me"
me=$(curl --fail-with-body -sS "$base_url/auth/me" \
    -H "Authorization: Bearer $token" | json_field email)
[ "$me" = "$email" ]

echo "me without a token is 401"
code=$(curl -sS -o /dev/null -w '%{http_code}' "$base_url/auth/me")
[ "$code" = "401" ]

echo "all good"
