"""担当の文の言い回し (待ち・急ぎ・止める指示など) を見分ける正規表現のインターフェース。

動きを決めるものは、まず欄で読む。欄はどの言語でも同じ書き方の 1 行で、言い回しに頼らない:
- waiting: <待つ相手と物>  (担当が止まる前の最後の文)
- urgent: yes             (窓口へ送る文。窓口に頼むことが要らないと書いてあっても届ける)
欄の無い文は言い回しで見分ける。言い回しは言語ごとの表 lang_<言語>.py の PHRASES に置く (レイヤーの値 language。既定 ja)。
ほかの言語は、レイヤーのアダプターのフォルダ layers/<種類>/lang_<言語>.py を足せばよい。表に無いキーは何にも当たらない
"""
import importlib.util
import os
import re
import sys

import layers

HERE = os.path.dirname(os.path.abspath(__file__))
NOTHING = r'(?!)'
URGENT_FIELD = r'(?m:^[ \t]*[Uu]rgent[ \t]*:[ \t]*[Yy]es\b)'
_URGENT_LINE = re.compile(URGENT_FIELD)
_WAITING_LINE = re.compile(r'^[ \t]*[Ww]aiting[ \t]*:[ \t]*(\S.*)$', re.M)
WAITING_ON_US = re.compile(r'\b(owner|coordinator)\b', re.I)  # 窓口か本人を待つなら、質問を出していることが要る


class Raw(str):
    """正規表現のまま差し込む文"""


def language():
    return str(layers.value('language') or 'ja')


def phrases():
    """今の言語の表 (後の種類のレイヤーの lang_<言語>.py が、コアの同じ言語の表のキーを置き換える)"""
    name = f'lang_{language()}'
    out = {}
    path = os.path.join(HERE, name + '.py')
    if re.fullmatch(r'lang_\w+', name) and os.path.isfile(path):
        key = 'coord_' + name
        if key not in sys.modules:
            spec = importlib.util.spec_from_file_location(key, path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sys.modules[key] = mod
        out.update(sys.modules[key].PHRASES)
    for kind in layers.KINDS:
        mod = layers.module(kind, name)
        out.update(getattr(mod, 'PHRASES', None) or {})
    return out


def phrase(key, **fill):
    """キー key の正規表現の文字列。<名前> は fill の語に置き換える (語は文字のまま探す。Raw なら正規表現のまま)"""
    text = phrases().get(key) or NOTHING
    for name, word in fill.items():
        text = text.replace(f'<{name}>', word if isinstance(word, Raw) else re.escape(str(word)))
    return text


def pattern(key, **fill):
    return re.compile(phrase(key, **fill))


def urgent(text):
    """欄 urgent: yes があるか"""
    return bool(_URGENT_LINE.search(str(text or '')))


def waiting_on(text):
    """欄 waiting: の内容 (待つ相手と物)。無ければ None"""
    m = None
    for m in _WAITING_LINE.finditer(str(text or '')):
        pass
    return m.group(1).strip() if m else None
