"""承認の種類と、一覧のチケットがどの承認の質問か (時点) を当てる小さな部品。領域の欄の読み方と、差し戻しの分け役の会話の突き合わせも持つ。

承認の種類と時点はプロジェクトのもの (リリースの流れ・PR・別のリポジトリの適用など)。どれも使う時に読む。
- 種類の並び (approvals): レイヤーの値 approvals。無ければ一般の種類だけ
- 種類ごとの時点 (approval_moments): レイヤーの値 approval_moments ({種類: [時点の名前か文]})。名前はアダプターの MOMENT_NAMES で文にする
- approval の欄の無いチケットの時点の当て方 (moment_guesses): アダプターの登録の並び APPROVAL_MOMENT_GUESSES (関数 (チケット, 題と決めることの文) → [時点])
時点の当たったチケットの答えは、窓口のスクリプトが担当へ自動で渡さず窓口が渡す。
"""
import re

import agent
import layers

# 一般の承認の種類: 人に送る (external_send)・設計 (design)・承認の要らない (none)。製品の種類 (PR・リリース・計画など) はレイヤーの値 approvals で並べ直す
GENERAL_APPROVALS = ('external_send', 'design', 'none')


def approvals():
    return tuple(layers.value('approvals') or GENERAL_APPROVALS)


def approval_moments():
    names = dict(layers.impl_value('MOMENT_NAMES') or {})
    return {k: tuple(names.get(m, m) for m in v) for k, v in (layers.value('approval_moments') or {}).items()}


def moment_guesses():
    return tuple(layers.guarded(g, '承認の時点の当て方') for kind in layers.KINDS for g in getattr(layers.impl(kind), 'APPROVAL_MOMENT_GUESSES', ()) or ())


QUOTED = re.compile(r'「[^」]*」|『[^』]*』')


def approvals_of(item):
    """approval の欄 (1 つの値か配列) を一覧にする"""
    value = item.get('approval')
    values = value if isinstance(value, list) else [value] if value else []
    return [str(x) for x in values if x]


def moments_of(item):
    """一覧のチケットがどの承認の時点の質問か。approval の欄があれば欄だけで決め、無ければプロジェクトの当て方で
    題・決めること (引用の「」の中は除く)・段階から当てる。当たったチケットの答えは、担当へ自動で渡さず窓口が渡す"""
    if item.get('approval'):
        return list(dict.fromkeys(m for x in approvals_of(item) for m in approval_moments().get(x, ())))
    head = QUOTED.sub('', f"{item.get('title') or ''} {item.get('decide') or ''}")
    return list(dict.fromkeys(m for guess in moment_guesses() for m in guess(item, head) or ()))


def item_areas(value):
    """area の欄 (文字列か配列) を領域の一覧にする"""
    values = value if isinstance(value, list) else [value]
    return [str(x).strip() for x in values if str(x or '').strip()]


# ---- 差し戻しの分け役 (coord_rejections) の会話の突き合わせ ----
# 会話の記録の探し方と読み方はエージェントのアダプター (agent.subagent_transcript)
def judge_how_record():
    """判定役の依頼の仕方と会話の id の残し方 (エージェントの言葉 record_how。使う時に読む)"""
    return agent.subagent_words().get('record_how') or (
        '頼む文だけを依頼に入れて (前置き・ファイル渡しをしない) 経緯を知らない別の判定役に依頼、'
        '返ってきた会話の id を記録に残す')


def squash_text(text):
    return re.sub(r'\s+', '', str(text or ''))


def judge_transcript(agent_id):
    """判定役 (エージェントの下位のエージェント) の会話の、最初の依頼・最後の返事・始めた時刻・種類 ({path, first, last, started, agent_type})。記録が無ければ None"""
    return agent.subagent_transcript(agent_id) if agent_id else None


def judge_transcript_errors(agent_id, request, answer, asked_t=None, used=(), transcript=None):
    """分け役の会話と、記録に残す答えを突き合わせる (頼んだまとまりの答えを取り違えないため)。返り値はエラーの文の一覧"""
    if not agent_id:
        return [f'頼んだ判定役の会話の id が無い。{judge_how_record()}']
    tr = transcript or judge_transcript(agent_id)
    if not tr:
        return [f'会話 {agent_id} の記録が見つからない。{judge_how_record()}']
    errors = []
    if not request:
        errors.append('頼んだ文が残っていない。依頼し直す')
    elif squash_text(tr.get('first')) != squash_text(request):
        errors.append(f'会話 {agent_id} の最初の依頼が、頼んだ文そのままでない。{judge_how_record()}')
    if agent_id in set(used or ()):
        errors.append(f'会話 {agent_id} の答えは、前の回にもう残した')
    if not str(answer or '').strip():
        errors.append('残す答えが空')
    return errors
