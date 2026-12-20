#!/bin/sh
# Only run inside the new private Alpine disk, never on the host.
set -eu
report() { printf '\nBOYI:%s\n' "$1" > /dev/ttyS0; }
stage=boot
finish() {
    trap - EXIT
    report "$stage"
    sync
    /sbin/poweroff
}
trap finish EXIT
report cloud
rc-update del sshd default >/dev/null 2>&1 || :
rc-service sshd stop >/dev/null 2>&1 || :
stage=space
df -Pm / | awk 'NR==2 {exit !($4>8192)}'
stage=archive
test -b /dev/vdb
stage=packages
report "$stage"
printf '%s\n' https://dl-cdn.alpinelinux.org/alpine/v3.22/main https://dl-cdn.alpinelinux.org/alpine/v3.22/community >/etc/apk/repositories
apk add --no-cache docker docker-openrc acpid
stage=services
rc-update add acpid default
mkdir -p /etc/acpi/events /etc/docker
printf 'event=button/power.*\naction=/sbin/poweroff\n' >/etc/acpi/events/power
rc-update add cgroups boot
if [ ! -e /sys/fs/cgroup/cgroup.controllers ]; then
    rc-service cgroups start
fi
# Inside the VM only. No host adapters, no Docker bridge, no published host port.
cat >/etc/docker/daemon.json <<'EOF'
{"bridge":"none","iptables":false,"ip6tables":false,"ip-forward":false,"ip-masq":false,"log-driver":"none"}
EOF
stage=engine
report "$stage"
dockerd >/run/setup-engine.log 2>&1 &
pid=$!
for n in $(seq 1 50); do
    docker info >/dev/null 2>&1 && break
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
done
if ! docker info >/dev/null 2>&1; then
    for term in overlay cgroup permission storage containerd daemon.json kernel; do
        if grep -qi "$term" /run/setup-engine.log; then report "check-$term"; fi
    done
    exit 1
fi
stage=import
report "$stage"
docker load -i /dev/vdb
docker image inspect 1panel/maxkb:v3.0.0 >/dev/null
stage=create
report "$stage"
mkdir -p /srv/boyi
docker create --name maxkb --network host --restart no --log-driver none -v /srv/boyi:/opt/maxkb 1panel/maxkb:v3.0.0 >/dev/null
# Use an explicit service: a container which was only created has never been started.
# Refuse to run the application on the low-memory commissioning/check boot.
cat >/etc/init.d/boyi <<'SERVICE'
#!/sbin/openrc-run
depend() {
    need docker net
    after acpid
}
start() {
    for n in $(seq 1 35); do docker info >/dev/null 2>&1 && break; sleep 1; done
    docker image inspect 1panel/maxkb:v3.0.0 >/dev/null || return 1
    docker inspect maxkb >/dev/null || return 1
    if ! awk '/MemTotal:/ { k=$2 } END { exit !(k >= 7340032) }' /proc/meminfo; then
        echo BOYI:diagnostic >/dev/ttyS0
        return 0
    fi
    docker start maxkb >/dev/null
}
stop() {
    docker stop -t 60 maxkb >/dev/null
}
SERVICE
chmod +x /etc/init.d/boyi
rc-update add docker default
rc-update add boyi default
kill -TERM "$pid"
wait "$pid"
for service in cloud-init cloud-init-local cloud-config cloud-final; do
    rc-update del "$service" -a >/dev/null 2>&1 || :
done
touch /etc/cloud/cloud-init.disabled
stage=complete
