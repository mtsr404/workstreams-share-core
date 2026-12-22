// 開いている画面の部品の見た目の計算値を JSON で返す。ブラウザの自動操作の、ページの中で関数を流すコマンド (evaluate・eval など) にこの関数を渡して使う。
// 使い方: 引数の selector を比べたい部品の外枠 (パネル・モーダルの本体) に書き換え、新しい画面と、同じ共通部品を使う既存の画面の両方で流す。
// 返った JSON をそれぞれファイルに保存し、coord-style-diff <新しい画面.json> <既存の画面.json> で比べる。
// パネルの背景色のような小さな違いは、録画や画面のコピーを見比べても窓口も担当も見つけにくい。
(selector = '[role="dialog"]') => {
  const PROPS = ['backgroundColor', 'color', 'fontSize', 'fontWeight', 'borderTopWidth', 'borderTopColor', 'borderTopLeftRadius',
    'boxShadow', 'paddingTop', 'paddingLeft', 'width', 'maxWidth'];
  const root = [...document.querySelectorAll(selector)].filter((el) => el.getBoundingClientRect().width > 0).pop();
  if (!root) return JSON.stringify({ error: `${selector} が見つからない` });
  const pick = (el) => Object.fromEntries(PROPS.map((p) => [p, getComputedStyle(el)[p]]));
  const box = root.getBoundingClientRect();
  // 外枠の面積の 3 割以上を覆う要素の背景色 (外枠が透明で、内側の要素が色を持つ作りでも拾う)
  const surfaces = [...new Set([root, ...root.querySelectorAll('*')].filter((el) => {
    const r = el.getBoundingClientRect();
    const painted = getComputedStyle(el).backgroundColor;
    return r.width * r.height >= box.width * box.height * 0.3 && painted !== 'rgba(0, 0, 0, 0)' && painted !== 'transparent';
  }).map((el) => getComputedStyle(el).backgroundColor))].sort();
  const title = root.querySelector('h1, h2, h3, [class*="title" i]');
  return JSON.stringify({ selector, root: pick(root), surfaces, title: title ? pick(title) : null, bodyBackground: getComputedStyle(document.body).backgroundColor });
}
