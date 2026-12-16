"""Install only a public key on a Linux server; private keys stay on this PC."""
import argparse
import base64
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.send_assignment import find_ssh_tool


def install_command(public_key):
    key = public_key.strip()
    if '\n' in key or '\r' in key or not re.fullmatch(r'(ssh-ed25519|ssh-rsa|ecdsa-sha2-[^ ]+) [A-Za-z0-9+/=]+(?: [^\r\n]*)?',key):
        raise ValueError('expected one OpenSSH public key line')
    encoded = base64.b64encode(key.encode()).decode()
    return ("set -eu; umask 077; mkdir -p \"$HOME/.ssh\"; "
        "touch \"$HOME/.ssh/authorized_keys\"; "
        f"key=$(printf %s {encoded} | base64 -d); "
        "if ! grep -qxF -- \"$key\" \"$HOME/.ssh/authorized_keys\"; then "
        "printf '\\n%s\\n' \"$key\" >> \"$HOME/.ssh/authorized_keys\"; fi; "
        "chmod 700 \"$HOME/.ssh\"; chmod 600 \"$HOME/.ssh/authorized_keys\"; printf 'PUBLIC_KEY_INSTALLED\\n'")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--server',default='47.111.159.50')
    p.add_argument('--user',default='root')
    p.add_argument('--port',type=int,default=22)
    p.add_argument('--identity-file',type=Path,default=Path.home()/'.ssh/id_ed25519')
    p.add_argument('--check-only',action='store_true')
    args = p.parse_args()
    server = str(ipaddress.IPv4Address(args.server))
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*',args.user) or not 1 <= args.port <= 65535:
        raise ValueError('invalid SSH user or port')
    key = args.identity_file.expanduser().resolve()
    public = Path(str(key)+'.pub')
    ssh, keygen = find_ssh_tool('ssh'), find_ssh_tool('ssh-keygen')
    if not key.exists():
        if args.check_only or public.exists():
            raise ValueError('private key missing; existing public key will not be overwritten')
        key.parent.mkdir(parents=True,exist_ok=True)
        subprocess.run([keygen,'-t','ed25519','-a','100','-f',str(key),'-C','collector-client'],check=True)
    if not public.is_file():
        raise ValueError('matching .pub file not found; no existing key will be overwritten')
    subprocess.run([keygen,'-lf',str(public)],check=True)
    base = [ssh,'-p',str(args.port),'-o','ConnectTimeout=20','-i',str(key),'-o','IdentitiesOnly=yes']
    endpoint = args.user+'@'+server
    if not args.check_only:
        subprocess.run([*base,endpoint,install_command(public.read_text('utf-8-sig'))],check=True)
    result = subprocess.run([*base,'-o','BatchMode=yes','-o','PasswordAuthentication=no',
        '-o','KbdInteractiveAuthentication=no',endpoint,'printf SSH_KEY_OK'],check=False)
    print(json.dumps(dict(public_key_installed=not args.check_only,key_login_verified=result.returncode==0,
                         identity_file=str(key),server=server)))
    if result.returncode:
        print('Key-only check failed. If the key has a passphrase, load it into Windows ssh-agent and retry -CheckOnly.',file=sys.stderr)
        raise SystemExit(2)


if __name__ == '__main__':
    try:
        main()
    except (ValueError,subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        raise SystemExit(1)
