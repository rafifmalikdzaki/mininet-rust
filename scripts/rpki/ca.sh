set -eu
umask 077
mkdir -m 700 "$state"
cd "$state"
mkdir ca tals
mount -t tmpfs -o mode=0700,size=64m tmpfs ca
cd ca
mkdir -p data/ssl
# Resolve the private RRDP hostname inside the service's own mount namespace.
cat /etc/hosts >../hosts
echo '10.99.0.2 ca.iplab.test' >>../hosts
mount --bind "$PWD/../hosts" /etc/hosts
openssl rand -hex 32 >token
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=IPLab local TLS root' -keyout root.key -out root.pem 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj '/CN=ca.iplab.test' -keyout data/ssl/key.pem -out leaf.csr 2>/dev/null
printf '%s\n' 'subjectAltName=DNS:ca.iplab.test' 'basicConstraints=CA:FALSE' 'extendedKeyUsage=serverAuth' >leaf.ext
openssl x509 -req -in leaf.csr -CA root.pem -CAkey root.key -CAcreateserial -days 2 -extfile leaf.ext -out leaf.pem
cat leaf.pem root.pem >data/ssl/cert.pem
cp root.pem ../root.pem
cat >krill.conf <<CONF
ip = "10.99.0.2"
port = 3000
data_dir = "$PWD/data"
admin_token = "$(cat token)"
service_uri = "https://ca.iplab.test:3000/"
https_mode = "existing"
unix_socket_enabled = true
unix_socket = "$PWD/krill.sock"
bgp_riswhois_enabled = false
[testbed]
rrdp_base_uri = "https://ca.iplab.test:3000/rrdp/"
rsync_jail = "rsync://ca.iplab.test/repo/"
ta_aia = "rsync://ca.iplab.test/ta/ta.cer"
ta_uri = "https://ca.iplab.test:3000/ta/ta.cer"
CONF
krill -c krill.conf >krill.log 2>&1 </dev/null &
pid=$!
for i in $(seq 1 60); do
    if curl -fsS --unix-socket "$PWD/krill.sock" http://localhost/ta/ta.tal -o ../tals/registry.tal 2>/dev/null; then exit 0; fi
    kill -0 "$pid" || break
    sleep .5
done
tail -20 krill.log >&2
exit 1
