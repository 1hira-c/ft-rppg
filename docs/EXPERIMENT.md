# 実験計画と評価方法

> [!NOTE]
> この実験は終了しています。最終的な結果と判断は [RESULTS.md](RESULTS.md) を参照してください。この文書は当初の仮説と評価方法を再現可能な形で残すものです。

## 当初の目的

Paper_Trackerの近赤外カメラ映像から、VRChat利用中の心拍数をどの条件まで推定できるかを明らかにします。最初の成功条件は「平均誤差が小さい」だけでなく、「測れない場面を低信頼度として棄却できる」ことです。

## 当初の仮説

1. 安静時は口周囲または眼窩周囲の少なくとも一方から周期信号を得られる。
2. face/left-eye/right-eyeの複数ROIを統合すると、単一ROIより推定成功率が上がる。
3. 発話はface、瞬きはeyeの外乱になるため、3カメラの品質選択が有効である。
4. VRChatとPaperTrackerを同時実行しても、オフライン解析と同程度の精度を維持できる。

## 計画したフェーズ

### A. 信号の存在確認

- 60秒×5本
- 座位、無発話、できるだけ静止
- 同時に参照心拍を機器が提供する更新間隔のまま記録
- 各カメラを別々に解析
- 合格目安: 5本中4本以上で推定が成立し、参照との差が5 BPM以内

### B. ROIと窓長

- ROI: 全体、3×3 grid、手動皮膚ROI
- 窓長: 12、20、30秒
- 指標: MAE、95パーセンタイル誤差、推定可能時間率、遅延

### C. 外乱

- 通常発話
- 意図的な瞬き
- 表情変化
- 頭部運動
- PaperTrackerのみ / PaperTracker+SteamVR / PaperTracker+VRChat

外乱は一度に一つだけ加えます。

## 記録する情報

- 参照機器と装着部位
- PaperTracker版、ファームウェア版
- カメラ種別、明るさ、自動露光設定
- 開始時刻とクリップ名
- 条件ラベル
- 参照BPM
- 推定BPM、信頼度、SNR、ROI間一致度
- フレームレート、欠落、映像の飽和率

## 判定上の制限

- 周波数ピークだけでは、心拍の半分/2倍や動作周期を誤選択することがある。
- 30 fps未満でもBPM推定は可能だが、HRVや不整脈判定には使わない。
- Apple Watch + Pulsoidはおよそ5秒間隔のBPM参照であり、拍動時刻の正解ではない。運用上の追従を見る最新値と、解析窓全体の平均値を分けて報告し、HRV評価には使わない。
- 同じ被験者・同じ装着条件だけで閾値を最適化すると過学習になる。
- 最終評価では、アルゴリズム調整に使わない別セッションを残す。

## 3カメラ融合の判定

融合処理は各カメラの最大ピークをそのまま採用せず、上位8候補からカメラ間で近い候補をまとめ、全時系列でBPM変化と変化速度が滑らかな経路を選びます。Pulsoid CSVは経路確定後にだけ読み込み、候補選択や信頼度には使いません。

動き量は最初の約20秒の左右眼カメラ中央値を1.0として正規化します。30秒解析窓の中央値が1.7以上になると `motion_contaminated` にラッチし、1.3以下へ戻るまでBPMを出しません。これは、強い動作周期を心拍やその半分・2倍として報告するより欠測のほうが妥当、という判定です。したがって評価時はMAEだけでなく `availability_fraction` と棄却理由も必ず併記します。

### 2セッションの確認

`movement-02` を強動作棄却の設計用、先に取得済みだった `movement-01` を未調整検証用として使いました。

| セッション | 条件 | 可用率 | Pulsoid最新値 MAE | ±5 BPM内 | 30秒窓平均 MAE |
|---|---|---:|---:|---:|---:|
| movement-02 | 立位スクワット | 62.0% | 1.81 BPM | 93.6% | 5.44 BPM |
| movement-01 | 座位足踏み | 100.0% | 2.19 BPM | 87.8% | 4.33 BPM |

スクワット中は左右眼の動き量が安静時の最大約3.3倍になり、全カメラで約45/51 BPMの強い偽ピークが出ました。この区間の心拍変動を映像だけで独立に復元できたとは扱わず、動きが収まった後の86→65 BPMの回復追従だけを有効値としています。この数値は同一被験者2本だけの結果であり、一般精度ではありません。

最終的には、動作中の誤値を棄却できても可用率が不足するため、通常のVRChat利用を想定した連続測定には不十分と判断しました。

## ライブ比較画面

収録中は通常CSVを1秒ごとにフラッシュし、face・left-eye・right-eye・Pulsoidとライブ候補融合を同じUnix時刻軸で表示します。グラフは直近120秒のローリング表示です。ライブ融合は各カメラの上位8候補、カメラ間一致、時間連続性、正規化動き量を使い、Pulsoidを候補選択へ入れません。`motion_contaminated` や候補不一致は誤値で埋めず、黄色線の欠測として表示します。全時系列を使う最終評価には `*-fused.csv` を使います。グラフを閉じても収録プロセスには終了指示を送りません。

日常的な観察には `scripts/monitor.ps1` を使います。このモードは解析窓の信号だけをメモリに保持し、表示用の一時CSVを終了時に削除します。映像、trace、評価結果は保存せず、運動プロトコルやオフライン融合も実行しません。実験収録の比較画面と異なり、モニター画面を閉じると3カメラ解析も終了します。

## 技術資料

- [Paper Tracker公式仕様](https://papertracker.cn/): Eye Tracker Airの近赤外光源仕様
- [Comparison of Visible and Infrared Video Plethysmography Captured from Different Regions of the Human Face](https://pubmed.ncbi.nlm.nih.gov/33018920/): 顔の複数領域における可視/NIR VPG比較
- [Non-Contact Remote Measurement of Heart Rate Variability using Near-Infrared Photoplethysmography Imaging](https://pubmed.ncbi.nlm.nih.gov/30440524/): NIR PPGIと可視光の比較
- [Algorithmic principles of remote-PPG](https://research.tue.nl/en/publications/algorithmic-principles-of-remote-ppg/): RGB映像用POS法
- [Remote Photoplethysmography and Heart Rate Estimation by Dynamic Region of Interest Tracking](https://pubmed.ncbi.nlm.nih.gov/36085962/): 複数ROIの品質統合と適応的な測定時間
