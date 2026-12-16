"""Local authenticated, compressed verification hints; a miss always means recheck."""
import gzip
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import time
import uuid

MAGIC=b'HW1-VALIDATION-1\n'
MAX_BYTES=64*1024**2
MAX_DECODED_BYTES=128*1024**2


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


class ValidationRecords:
    def __init__(self,directory,policy,*,max_age=7*86400,clock=time.time):
        self.directory=Path(directory).absolute()
        self.policy,self.max_age,self.clock=policy,max_age,clock
        self._key=None
        self.errors=0

    def _secret(self):
        if self._key is not None:
            return self._key
        if self.directory.is_symlink():
            raise ValueError('validation cache directory must not be a symlink')
        self.directory.mkdir(parents=True,exist_ok=True)
        path=self.directory/'key.bin'
        if not path.exists():
            try:
                fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_BINARY',0),0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd,'wb') as stream:
                    stream.write(os.urandom(32)); stream.flush(); os.fsync(stream.fileno())
        if path.is_symlink() or not path.is_file() or path.stat().st_size!=32:
            raise ValueError('invalid local validation key')
        self._key=path.read_bytes()
        return self._key

    def _identity(self,kind,path):
        return dict(kind=kind,path=os.path.normcase(str(Path(path).absolute())),policy=self.policy)

    def _path(self,kind,path):
        return self.directory/(fingerprint(self._identity(kind,path))+'.vrec')

    def load(self,kind,path):
        record=self._path(kind,path)
        try:
            if not record.exists():
                return None
            if record.is_symlink() or not record.is_file() or record.stat().st_size>MAX_BYTES:
                return None
            raw=record.read_bytes()
            if not raw.startswith(MAGIC):
                return None
            signature,compressed=raw[len(MAGIC):].split(b'\n',1)
            if not hmac.compare_digest(signature,hmac.new(self._secret(),compressed,hashlib.sha256).hexdigest().encode()):
                return None
            with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
                decoded=stream.read(MAX_DECODED_BYTES+1)
            if len(decoded)>MAX_DECODED_BYTES:
                return None
            value=json.loads(decoded)
            if not isinstance(value,dict) or not isinstance(value.get('data'),dict):
                return None
            if value['identity']!=self._identity(kind,path):
                return None
            age=self.clock()-value['verified_at']
            if not -60<=age<=self.max_age:
                return None
            return value
        except (OSError,ValueError,KeyError,TypeError,EOFError):
            self.errors+=1
            return None

    def save(self,kind,path,data,*,verified_at):
        temporary=None
        try:
            value=dict(identity=self._identity(kind,path),verified_at=verified_at,data=data)
            encoded=canonical(value)
            if len(encoded)>MAX_DECODED_BYTES:
                return
            compressed=gzip.compress(encoded,compresslevel=3,mtime=0)
            body=MAGIC+hmac.new(self._secret(),compressed,hashlib.sha256).hexdigest().encode()+b'\n'+compressed
            if len(body)>MAX_BYTES:
                return
            target=self._path(kind,path)
            if target.is_symlink():
                return
            temporary=target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp')
            with temporary.open('xb') as stream:
                stream.write(body); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary,target)
        except (OSError,ValueError,TypeError):
            self.errors+=1  # Optional acceleration must not make a valid import fail.
        finally:
            if temporary is not None:
                try:
                    if temporary.exists(): temporary.unlink()
                except OSError: pass

    def discard(self,kind,path):
        try:
            target=self._path(kind,path)
            if target.exists() and not target.is_symlink():
                target.unlink()
        except OSError:
            self.errors+=1
