"""Claude Code のフックの入出力: stdin の JSON を読み、判断をスキルのコア (scripts/coord-template) の関数に任せ、Claude Code の形で出す。

スキルのフォルダ: 環境変数 WORKSTREAMS_SKILL、無ければこのフォルダの 3 つ上 (組み立てたフォルダの layers/agent/hooks/ にあるとき)。
フックを別の場所 (エージェントの設定の hooks/ など) へコピーして使うときは、WORKSTREAMS_SKILL を入れるか、フックの隣の workstreams-skill にスキルのフォルダを 1 行で書く。フォルダが見つからなければ、フックは何もしない。
"""
import atexit
import json
import os
import re
import sys
import time

_STARTED = time.monotonic()
_FIRED = []  # このフックの 1 回で出した答え [(止め方, 文)]。試しのフックなら終わりに記録へ残す (coord_trials)

HERE = os.path.dirname(os.path.abspath(__file__))
CONTEXT_LIMIT = 10000  # フックが会話に足す文の上限 (Claude Code の文書。超えると末尾が切れる)
SHELL_TOOL = 'Bash'
SKILL_FILE = 'workstreams-skill'  # フックを別の場所へコピーしたとき、コピーしたスクリプトがスキルのフォルダを 1 行で書いておくファイル (フックの隣)


def skill_dir():
    """スキルのフォルダ。環境変数 WORKSTREAMS_SKILL > フックの隣の workstreams-skill の 1 行 > このフォルダの 3 つ上"""
    env = os.environ.get('WORKSTREAMS_SKILL')
    if env:
        return os.path.expanduser(env)
    try:
        with open(os.path.join(HERE, SKILL_FILE), encoding='utf-8') as f:
            line = f.readline().strip()
        if line:
            return os.path.expanduser(line)
    except OSError:
        pass
    return os.path.normpath(os.path.join(HERE, '..', '..', '..'))


def setup():
    """コアのモジュール (scripts/coord-template と scripts) を読めるようにする。スキルのフォルダが見つからなければ False"""
    skill = skill_dir()
    template = os.path.join(skill, 'scripts', 'coord-template')
    if not os.path.isfile(os.path.join(template, 'layers.py')):
        return False
    for p in (os.path.join(skill, 'scripts'), template):
        if p not in sys.path:
            sys.path.insert(0, p)
    return True


def _record_run():
    """試しのフックの 1 回を記録に残す (止めた・文を足した・何もしない、とかかった時間)。setup を通らずに終わった回も数える。
    書けなくてもフックの答えは変えない"""
    try:
        if not setup():
            return
        import coord_trials
        name = _hook_name()
        if not coord_trials.tracked(name):
            return
        decision, sample = _FIRED[-1] if _FIRED else (None, '')
        # 時間は読み込みから記録の直前まで (試しかを確認する読み込みも、フックの 1 回の重さに入れる)
        coord_trials.record_hook(name, decision, round((time.monotonic() - _STARTED) * 1000), sample)
    except Exception:  # noqa: BLE001
        pass


def reword(text, key):
    """コアの一般の文を、レイヤーの言い方に置き換える。どのレイヤーの値にも key: [[一般の言い方, そのレイヤーの言い方], ...] を置ける
    (例: 実行環境の「会話」→ その実行環境の呼び名、プロジェクトの「ほかの人」→ その製品の人の名前)。レイヤーの順に当てる。無ければそのまま"""
    if not isinstance(text, str):
        return text
    try:
        import layers
        for kind in layers.KINDS:
            for pair in layers.values(kind).get(key) or []:
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0]:
                    text = text.replace(str(pair[0]), str(pair[1]))
    except Exception:  # noqa: BLE001  置き換えられなくても文は出す
        pass
    return text


def emit(obj):
    """フックの答えを stdout に出す。本人に見せる文はコアの shown (レイヤーが消す言い方を消す) を通す。
    試しの期限を過ぎて答え待ちのフックは、止めずに文を足すだけにする (coord_trials)"""
    obj = _eased(obj)
    _FIRED.append(_decision(obj))
    try:
        import coord_turn_rules
        obj = coord_turn_rules.shown(obj)
    except Exception:  # noqa: BLE001  消せなくても答えは出す
        pass
    print(json.dumps(obj, ensure_ascii=False))


def _hook_name():
    return os.path.splitext(os.path.basename(sys.argv[0]))[0]


def _eased(obj):
    """試しの期限を過ぎて本人の答えが無いフックの止め (deny・block) を、文を足すだけの答えに替える。読めなければそのまま"""
    decision, text = _decision(obj)
    if decision not in ('deny', 'block'):
        return obj
    try:
        import coord_trials
        if not coord_trials.overdue(_hook_name()):
            return obj
    except Exception:  # noqa: BLE001
        return obj
    note = f'(試しの期限を過ぎて答え待ちのため止めない) {text}'
    if decision == 'deny':
        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'additionalContext': note}}
    return {'systemMessage': note}  # Stop は文を足す欄が無いので、利用者への通知にする


def _decision(obj):
    """答えの止め方 ('deny' / 'block' / 'context' / None) と文"""
    spec = (obj or {}).get('hookSpecificOutput') or {}
    if spec.get('permissionDecision') == 'deny':
        return 'deny', spec.get('permissionDecisionReason') or ''
    if (obj or {}).get('decision') == 'block':
        return 'block', obj.get('reason') or ''
    if spec.get('additionalContext'):
        return 'context', spec.get('additionalContext')
    if (obj or {}).get('systemMessage'):
        return 'context', obj.get('systemMessage')
    return None, ''


def deny(reason):
    """PreToolUse: ツールの呼び出しを止める"""
    emit({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': reason}})


def block(reason):
    """Stop: 応答を終えさせず、reason を渡して続けさせる"""
    emit({'decision': 'block', 'reason': reason})


def add_context(event, text):
    """UserPromptSubmit・PreToolUse: 会話に文を足す (許す・止めるは決めない)"""
    emit({'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}})


def ran_ok(response):
    """PostToolUse の tool_response から、コマンドが最後まで流れて失敗しなかったか。tool_response に終わりの値が無いことがあるので、
    出力が実行環境の失敗の書き方 (インターフェース runtime.pattern('command_failed')) で始まるものも失敗と読む"""
    resp = response if isinstance(response, dict) else {'stdout': str(response or '')}
    if resp.get('interrupted') or any(resp.get(k) not in (None, 0) for k in ('exit_code', 'exitCode', 'returncode')):
        return False
    try:
        import runtime
        failed = runtime.pattern('command_failed')
    except Exception:  # noqa: BLE001  インターフェースが読めなければ出力では見分けない
        return True
    return not any(re.match(failed, str(resp.get(k) or '')) for k in ('stdout', 'stderr'))


atexit.register(_record_run)  # どのフックも 1 回ごとに数える (試しのフックだけが記録に残る)
