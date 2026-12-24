"""検査の結果: 検査の名前の付いた文と、その名前で決まる強さ (止める / 注意 / 出さない)。

強さを文の書き出しから読むと、文を直したり別の言葉に訳したりしただけで、止めるものが注意に落ちる。だから検査の名前で決める。
強さの決め方 (先に当たったもの):
1. 秘密の値の検査 (LOCKED) はいつも止める
2. レイヤーの値 check_levels の {検査の名前: "block" | "warn" | "off"} (layers.KINDS の後の種類が勝つ)
3. レイヤーのアダプターの CHECK_LEVELS (同じ形。検査を登録したレイヤーが、その検査の既定を書く)
4. コアの CHECK_LEVELS。どこにも無い名前は注意
試しの検査 (coord_trials) は、期限を過ぎて本人の答えが無い間は止めずに注意にする。止めた文を --pass-check で通したものも注意にし、記録に残す。
名前の付いていない文と、読めない強さは止める側に倒す。
"""
import functools

import layers

LEVELS = ('block', 'warn', 'off')
LOCKED = ('secret_errors',)
# コアのチェックのうち止めるもの。チケットとして壊れていて画面に出せないもの・本人に聞く理由と確認したことの欠け
CHECK_LEVELS = {'item_shape_errors': 'block', 'missing_basis_errors': 'block',
                # ほかを待つのに待つものが無い要求を抜けに数える (coord_requests)
                'request_gap_wait': 'warn',
                # 灰色の小さい字の欄 (how・選択肢の説明) に説明を詰め込んだチケット
                'how_overload_errors': 'block',
                # 本人に開かせる物へのボタンの無いチケット
                'open_target_missing_errors': 'block',
                # 選択肢の説明が画面で空になるチケット
                'option_field_errors': 'block'}


class Finding(str):
    """チェックの文。check が、その文を出したチェックの名前"""

    def __new__(cls, text, check):
        self = super().__new__(cls, text)
        self.check = check
        return self


def tag(check, errors):
    """チェック check の返した文に名前を付ける (もう名前のあるものはそのまま)"""
    return [e if isinstance(e, Finding) else Finding(e, check) for e in errors or []]


def finding(fn):
    """返す文に、自分の名前を付けるチェックにする。試しのチェックなら 1 回ごとの時間も残す (coord_trials.measured)"""
    import coord_trials
    timed = coord_trials.measured(fn.__name__, 'finding', fn)

    @functools.wraps(fn)
    def named(*a, **kw):
        return tag(fn.__name__, timed(*a, **kw))
    return named


def level(error):
    """文の強さ ('block' / 'warn' / 'off')"""
    check = getattr(error, 'check', None)
    if not check or check in LOCKED:
        return 'block'
    tables = [layers.values(k).get('check_levels') for k in reversed(layers.KINDS)]
    tables += [getattr(layers.impl(k), 'CHECK_LEVELS', None) for k in reversed(layers.KINDS)]
    for t in tables + [CHECK_LEVELS]:
        if isinstance(t, dict) and check in t:
            lv = t[check] if t[check] in LEVELS else 'block'
            if lv == 'block' and _trial_eased(check):
                return 'warn'
            return lv
    return 'warn'


def _trial_eased(check):
    """試しのチェックの止めを注意に落とすか (期限を過ぎて答え待ち)。試しの記録が読めなければ落とさない"""
    try:
        import coord_trials
        return coord_trials.overdue(check)
    except Exception:  # noqa: BLE001
        return False


def noted(errors, act=None, item=None):
    """split を通らずに止める・注意に出す文を、当たった記録に残して、そのまま返す。act は呼ぶ側での扱い ('block' / 'warn'。None は登録の強さ)。
    記録が無いと、効果検証の期限の日に「1 回も出ていない」と数え、要るチェックを外す案になる"""
    try:
        import coord_trials
        coord_trials.note_gate([(e, act or level(e), None) for e in errors or []], (item or {}).get('id'))
    except Exception:  # noqa: BLE001  記録が書けなくても、文は出す
        pass
    return errors


def split(errors, passes=None, item=None):
    """(止める文, 注意の文)。出さない文はどちらにも入れない。試しのチェックの文を記録に残す (coord_trials.quiet の中では残さない)。
    passes は、目の前の 1 件のチケットについて --pass-check で理由を書いた試しのチェック {名前: 理由}。その止めを注意にする
    (同じコマンドの中で検めるほかのチケットには効かせない)。item (目の前のチケット) があれば、その id を記録に残す"""
    levels = [(e, level(e)) for e in errors or []]
    try:
        import coord_trials
        marked = [(e, lv, coord_trials.passed(getattr(e, 'check', None), passes) if lv == 'block' else None) for e, lv in levels]
        coord_trials.note_gate(marked, (item or {}).get('id'))
        levels = [(e, 'warn' if why else lv) for e, lv, why in marked]
    except Exception:  # noqa: BLE001  試しの記録が書けなくても分け方は変えない
        pass
    return [e for e, lv in levels if lv == 'block'], [e for e, lv in levels if lv == 'warn']
