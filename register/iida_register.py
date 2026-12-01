"""Start Iida's business register using the owner's Rafchu sign-in."""
import os
from pathlib import Path


def configure():
    from brand_settings import data_dir, env
    if os.environ.get('RAFCHU_MANAGED_WORKSPACE') == 'iida':
        return
    owner_path = Path(os.environ.get('IIDA_REGISTER_OWNER_DB') or env('DB')).expanduser().resolve()
    directory = data_dir() / 'workspaces' / 'iida'
    # Existing integrations read the register settings at import time. Give this process
    # only Iida's service settings, with the primary database reserved for authentication.
    personal = {k.removeprefix('IIDA_REGISTER_'): v for k, v in os.environ.items()
                if k.startswith('IIDA_REGISTER_') and k != 'IIDA_REGISTER_OWNER_DB'}
    for key in list(os.environ):
        if key.startswith('RAFCHU_REGISTER_'):
            del os.environ[key]
    os.environ.update({'RAFCHU_REGISTER_'+key: value for key, value in personal.items()})
    os.environ.setdefault('RAFCHU_REGISTER_DATA_DIR', str(directory))
    os.environ['RAFCHU_MANAGED_WORKSPACE'] = 'iida'
    os.environ['RAFCHU_MANAGING_DB'] = str(owner_path)


def create_app():
    configure()
    from shared_store import _db_path, _shared_origin
    from server import Store
    os.umask(0o077)
    return Store(_db_path(), _shared_origin(), shared=True)


if __name__ == '__main__':
    configure()
    from server import main
    main()
