"""コアのテストで、外側のレイヤーを試しのアダプターに置き換える。

コアのテストは、組み立てたフォルダにどのレイヤーがあっても無くても、同じ結果になるように書く。
外側に頼む振る舞いを確認するときは、ここで試しのレイヤーを作って差す。

    from fakes import FakeLayers

    with FakeLayers(runtime={'impl': 'def send_to_session(cfg, sid, text, **kw):\\n    SENT.append(text)\\n    return True, ""\\nSENT = []'},
                    project={'layer.json': {'priority_order': ['high']}}) as fl:
        ...
        fl.module('runtime').SENT

- 種類ごとに {'impl': <impl.py の内容>, '<名前>': <<名前>.py の内容>, 'layer.json': <値>, 'values.d/<x>.json': <値>, '<名前>.sh': <内容>} を渡す
- 渡さなかった種類は無い (コアだけのフォルダと同じ)。FakeLayers() は「どの種類も無い」を作る
- 入ると環境変数 COORD_LAYERS_DIR を試しのフォルダに向け、読み込んだアダプターのコピーを捨てる。出ると元に戻す
"""
import json
import os
import shutil
import sys
import tempfile

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import own_tmp  # noqa: E402

own_tmp.start()  # レイヤーを読む前に作る一時フォルダも、終わりに消える所に入れる


def _forget_layer_modules():
    for k in [k for k in sys.modules if k.startswith('coord_layer_')]:
        del sys.modules[k]


class FakeLayers:
    def __init__(self, **kinds):
        self.kinds = kinds
        self.dir = None
        self._old = None

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix='coord-fake-layers-')
        for kind, files in self.kinds.items():
            base = os.path.join(self.dir, kind)
            os.makedirs(base, exist_ok=True)
            for name, body in (files or {}).items():
                path = os.path.join(base, name if name.endswith(('.json', '.sh', '.mjs', '.py')) else name + '.py')
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w', encoding='utf-8') as f:
                    if path.endswith('.json'):
                        json.dump(body, f, ensure_ascii=False)
                    else:
                        f.write(body)
        self._old = os.environ.get('COORD_LAYERS_DIR')
        os.environ['COORD_LAYERS_DIR'] = self.dir
        _forget_layer_modules()
        return self

    def __exit__(self, *exc):
        if self._old is None:
            os.environ.pop('COORD_LAYERS_DIR', None)
        else:
            os.environ['COORD_LAYERS_DIR'] = self._old
        _forget_layer_modules()
        shutil.rmtree(self.dir, True)
        return False

    def module(self, kind, name='impl'):
        if TEMPLATE not in sys.path:
            sys.path.insert(0, TEMPLATE)
        import layers
        return layers.module(kind, name)


def no_layers():
    """どの種類のレイヤーも無い形 (コアだけのフォルダと同じ)"""
    return FakeLayers()


# 試しのコードホスト (codehost の impl.py)。FakeLayers(codehost={'impl': CODEHOST}) で差す。
# 問い合わせの argv は ['ch', <kind>, <引数>..., '--<鍵>', <値>...]、答えはインターフェースの一般の欄の名前のまま (読み替えない)。
# PR の URL は https://code.example/<リポジトリ>/pull/<番号>、リモートの URL は https://code.example/<リポジトリ>.git
CODEHOST = '''
import json
import re
import subprocess


def cmd(kind, *args, **opts):
    argv = ['ch', kind] + [str(a) for a in args]
    for k, v in opts.items():
        if v is not None:
            argv += ['--' + k, str(v)]
    return argv


def _query(kind, *args, run=None, timeout=30, cwd=None, any_code=False, text=False, **opts):
    kw = {'capture_output': True, 'text': True, 'timeout': timeout, **({'cwd': cwd} if cwd else {})}
    try:
        r = (run or subprocess.run)(cmd(kind, *args, **opts), **kw)
        if r.returncode != 0 and not any_code:
            return None
        return ((r.stdout or '').strip() or None) if text else json.loads(r.stdout or 'null')
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _rows(kind, rows):
    return rows if isinstance(rows, list) else None


def pr_list(**kw):
    return _rows('pr', _query('pr_list', **kw))


def pr_view(number, **kw):
    p = _query('pr_view', number, **kw)
    return p if isinstance(p, dict) else None


def pr_checks(number, **kw):
    return _rows('check', _query('pr_checks', number, any_code=True, **kw))


def run_list(**kw):
    return _rows('run', _query('run_list', **kw))


def run_view(run_id, **kw):
    r = _query('run_view', run_id, **kw)
    return r if isinstance(r, dict) else None


def default_branch(path, **kw):
    return _query('default_branch', cwd=path, text=True, **kw)


def pr_url(repo, number):
    return f'https://code.example/{repo}/pull/{number}'


PR_URL = re.compile(r'https://code\\.example/[\\w.-]+/[\\w.-]+/pull/\\d+')


def repo_of_remote(url):
    m = re.fullmatch(r'https://code\\.example/([\\w.-]+/[\\w.-]+?)(?:\\.git)?', url or '')
    return m.group(1) if m else None
'''


def codehost_opt(argv, key):
    """試しのコードホストの argv から --<key> の値 (無ければ None)"""
    flag = '--' + key
    return argv[argv.index(flag) + 1] if flag in argv else None
