set -eu
cd "$state"
mount --bind "$PWD/hosts" /etc/hosts
routinator --no-rir-tals --extra-tals-dir "$PWD/tals" -r "$PWD/repository" \
    --rrdp-root-cert "$PWD/root.pem" --disable-rsync --allow-dubious-hosts server \
    --rtr 10.1.0.66:3323 --http 127.0.0.1:8323 --refresh 10 --retry 5 --expire 600 \
    --rtr-client-metrics >validator.log 2>&1 </dev/null &
pid=$!
for i in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:8323/status >/dev/null 2>&1; then exit 0; fi
    kill -0 "$pid" || break
    sleep .5
done
tail -20 validator.log >&2
exit 1
