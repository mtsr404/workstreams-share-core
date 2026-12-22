"""判定役 (エージェントの下位のエージェント。差し戻しの分け役) の会話をテストの中に作る。
会話の記録の探し方と読み方はエージェントのアダプター (agent.subagent_transcript) が持つので、ここではアダプターを試しの記録に差し替える。
記録との突き合わせに使うのは、会話の id と、会話の初めの依頼と終わりの返事"""
import datetime
import itertools
from unittest import mock

_ids = itertools.count(1)
_TALKS = {}  # フォルダ (テストの一時フォルダ) → {会話の id: 会話}


def use_roots(test, root):
    """判定役の会話を探す場所を、テストの一時フォルダ root に作った試しの会話だけにする"""
    talks = _TALKS.setdefault(root, {})
    p = mock.patch('agent.subagent_transcript', lambda agent_id: talks.get(agent_id))
    p.start()
    test.addCleanup(p.stop)
    test.addCleanup(lambda: _TALKS.pop(root, None))


def make_transcript(root, request, answer, agent_id=None, started=None, agent_type='helper'):
    """判定役の会話を 1 つ作り、その id を返す。started は始めた時刻 (epoch)。既定は今"""
    agent_id = agent_id or f'judge-{next(_ids)}'
    _TALKS.setdefault(root, {})[agent_id] = {'path': f'{root}/{agent_id}.log', 'first': request, 'last': answer,
                                             'started': started or datetime.datetime.now().timestamp(), 'agent_type': agent_type}
    return agent_id
