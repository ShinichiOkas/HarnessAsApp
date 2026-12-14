# アーキテクチャ整備の途中で見つけた不具合（見たことだけ・未調査・未着手）

依頼 `requests/20261214-1253-architecture-rules-and-checks.md` の範囲の外。依頼を閉じてから進め方を決める。

1. **comp-slide**: 幅 1,380px ほどの窓で、元に戻す・やり直すの枠がツールバー左の ◀ ▶ ボタンに重なる
2. **comp-slide**: `add_image` が読むフォルダーに画像を入れる手段がなく、実際には使えない
3. **comp-slide**: `add_icon` は透明な代替画像を埋め込むため、PowerPoint 以外ではアイコンが空白に見える
4. **comp-sheet**: 幅 1400px（既定の窓幅）で、表の最初のクリックでツールバーが折り返し、表が 1 行分（28px）下がる。最初のダブルクリックが別の行に当たることがある
5. **comp-sheet**: ページの読み込み時に 404 が 1 件出る（何の要求かは未確認）
6. **小さな補助関数の重なり（R03 の見直しで残った物）**: 文字のコピー（comp-note `web/app.js` と SDK の `comp-scribe.js`）・`escapeHtml`（comp-graph `web/graph-model.js` と SDK の `comp-dom.js`）・`call()`（comp-sheet と comp-slide。エラーの扱いが違う）・保存ダイアログが使えないときの処理
