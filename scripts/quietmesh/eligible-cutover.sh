#!/bin/sh
# Explicit owner review; never reset a stream or cursor.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo" >&2; exit 1; }
root=/var/lib/quietmesh-notification-source
consumer=/usr/local/libexec/quietmesh-eligible-consume.py
new=no
if [ ! -e "$root/approval.json" ]; then
    new=yes
    candidate=$(/usr/sbin/runuser -u quietmesh-notify -- /usr/bin/python3 -I "$consumer" review)
    printf '%s\n' "$candidate"
    printf 'Type ACTIVATE to bind this exact future-only cutoff: '
    read -r answer
    [ "$answer" = ACTIVATE ] || { echo "HOLD: not approved" >&2; exit 1; }
    /usr/bin/python3 -I -c '
import grp,json,os,sys,tempfile
root=sys.argv[1]; value=json.loads(sys.argv[2])
if value["activation_authorized"] is not False: raise SystemExit("HOLD candidate")
value["activation_authorized"]=True
fd,name=tempfile.mkstemp(prefix=".approval-",dir=root)
try:
    with os.fdopen(fd,"w") as h:
        os.fchown(h.fileno(),0,grp.getgrnam("quietmesh-notify").gr_gid)
        os.fchmod(h.fileno(),0o440)
        json.dump(value,h,sort_keys=True,separators=(",",":")); h.write("\n"); h.flush(); os.fsync(h.fileno())
    os.link(name,root+"/approval.json")
    os.unlink(name)
    d=os.open(root,os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(d)
    finally: os.close(d)
finally:
    if os.path.exists(name): os.unlink(name)
' "$root" "$candidate"
fi
if [ "$new" = yes ]; then
    /usr/sbin/runuser -u quietmesh-notify -- /usr/bin/python3 -I "$consumer" activate
else
    /usr/sbin/runuser -u quietmesh-notify -- /usr/bin/python3 -I "$consumer" poll
fi
systemctl enable --now quietmesh-eligible-consume.timer
systemctl start quietmesh-eligible-consume.service
