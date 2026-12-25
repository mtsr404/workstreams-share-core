"""フックのテストの共通: 組み立てたフォルダ (<スキル>/layers/agent/hooks/tests) から、スキルのフォルダとコアのモジュールを読む。
本物のスキル (WORKSTREAMS_SKILL) でなく、このテストのあるフォルダを試す"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.dirname(HERE)
SKILL = os.path.normpath(os.path.join(HOOKS, '..', '..', '..'))
TEMPLATE = os.path.join(SKILL, 'scripts', 'coord-template')
os.environ['WORKSTREAMS_SKILL'] = SKILL
for p in (os.path.join(SKILL, 'scripts'), TEMPLATE):
    if p not in sys.path:
        sys.path.insert(0, p)

import own_tmp  # noqa: E402

own_tmp.start()
os.environ.setdefault('COORD_TRIALS_DIR', __import__('tempfile').mkdtemp(prefix='coord-test-trials-'))  # フックの試しの記録を本物に書かない
import runtime  # noqa: E402


def write(path, obj):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False)


def run_hook(name, payload, session=None, registry=None, env=None, cwd=None):
    """フックを 1 回動かし (stdout, 終了コード) を返す。session はこのセッションの id (実行環境の環境変数に入れる)。env の値が None の鍵は外す"""
    e = {k: v for k, v in os.environ.items() if k != runtime.session_env()}
    if session:
        e[runtime.session_env()] = session
    if registry:
        e['COORD_REGISTRY_GLOB'] = registry
    for k, v in (env or {}).items():  # None はその環境変数を外す
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    r = subprocess.run([sys.executable, os.path.join(HOOKS, name)], input=payload if isinstance(payload, str) else json.dumps(payload),
                       capture_output=True, text=True, env=e, timeout=60, cwd=cwd)
    return r.stdout, r.returncode


def row(kind, at, blocks, **extra):
    """会話の記録 (Claude Code の jsonl) の 1 行"""
    return json.dumps({'type': kind, 'timestamp': at, 'message': {'content': blocks}, **extra}, ensure_ascii=False) + '\n'


def say(at, text):
    return row('assistant', at, [{'type': 'text', 'text': text}])


def run(at, command, **opts):
    return row('assistant', at, [{'type': 'tool_use', 'id': opts.pop('id', 'toolu_0001'), 'name': opts.pop('name', 'Bash'), 'input': {'command': command, **opts}}])


def hear(at, text, **extra):
    return row('user', at, [{'type': 'text', 'text': text}], **extra)
