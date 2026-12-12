# KaTeX 同梱版（Phase RND）

チャットバブルの数式・記号レンダリング（`$...$` / `$$...$$`）に使う。

| 項目 | 内容 |
|---|---|
| ライブラリ | [KaTeX](https://katex.org/) |
| バージョン | 0.18.1 |
| 取得元 | `https://registry.npmjs.org/katex/-/katex-0.18.1.tgz` （npm 公式 tarball） |
| ライセンス | MIT（同梱 `LICENSE`） |
| 同梱日 | 2026-07-25 |

## 同梱物

- `katex.min.js` — レンダラ本体（`katex.renderToString` のみ使う）
- `katex.min.css` — 数式スタイル＋`@font-face` 定義
- `fonts/*.woff2` — KaTeX 専用フォント **20 ファイル（woff2 のみ）**
- `LICENSE` — MIT ライセンス全文

## woff2 のみ同梱している理由

上流 dist は 1 書体につき `woff2` / `woff` / `ttf` の3形式（計60ファイル）を持つが、
`katex.min.css` の `src:` は **woff2 が先頭**にあり、対応ブラウザは woff2 を取得した時点で
以降の候補を要求しない。Mnemo の描画面は pywebview（WebView2 / WebKit）と
Chromium 系のみで、いずれも woff2 対応済み。よって woff2 のみ同梱し 3 分の 1 に削っている
（CSS は上流のまま無改変＝アップグレード時にそのまま差し替えられる）。

## 更新手順

1. 上記 URL のバージョンを差し替えて tarball を取得・展開
2. `dist/katex.min.js` / `dist/katex.min.css` / `LICENSE` / `dist/fonts/*.woff2` を本ディレクトリへコピー
3. 本 README のバージョン・同梱日を更新
4. `pwsh scripts/sync_shared_assets.ps1` で各コンパニオンへ同期
5. `pytest tests/test_math_rendering.py tests/test_shared_assets_parity.py` で確認

## CDN 参照ゼロ

オフライン動作維持のため CDN 参照は行わない。`auto-render.min.js`（上流の contrib）は
**使っていない** — markdown 解析との順序制御と誤爆ガードが必要なため、
共有ヘルパー `mnemo-math.js` が独自の走査・退避パスを持つ。
