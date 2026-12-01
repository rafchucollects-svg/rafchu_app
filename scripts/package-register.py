"""Build the private register download. Only distributable files in the manifest are included."""
import os
from pathlib import Path
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / 'register'
PUBLIC = ROOT / 'public'


def package():
    files = (REGISTER / 'package-files.txt').read_text(encoding='utf-8').splitlines()
    with tempfile.NamedTemporaryFile(dir=PUBLIC, suffix='.zip', delete=False) as temp:
        output = Path(temp.name)
    try:
        with ZipFile(output, 'w', compression=ZIP_DEFLATED) as bundle:
            for name in files:
                source = REGISTER / name
                if (not name or not source.is_file() or source.resolve() != source or
                        REGISTER not in source.resolve().parents):
                    raise ValueError(f'Invalid register package member {name}')
                info = ZipInfo('Rafchu Register/' + name)
                info.create_system = 3
                info.external_attr = (0o100755 if name.endswith('.command') else 0o100644) << 16
                bundle.writestr(info,source.read_bytes(),compress_type=ZIP_DEFLATED)
        output.chmod(0o644)
        os.replace(output, PUBLIC / 'rafchu-register.zip')
    finally:
        output.unlink(missing_ok=True)


if __name__ == '__main__':
    package()
