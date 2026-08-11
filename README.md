# ft-rPPG

**Experimental pulse-rate estimation from face-tracking camera video.**

フェイストラッキング機器に内蔵されたカメラ映像から、remote photoplethysmography（rPPG）で脈拍数を推定できるか検証した実験プロジェクトです。現在の実装が直接対応する機器は **PaperTrackerのみ** ですが、信号処理部分は通常の動画・Webカメラにも利用できます。

> [!IMPORTANT]
> この実験は完了しています。ほぼ静止・無発話の条件では脈拍由来と思われる信号を取得できましたが、通常のVRChat利用に含まれる体動・発話・表情変化に対して十分な信頼性は得られませんでした。

> [!WARNING]
> 医療機器ではありません。診断、服薬、運動強度、HRV、不整脈の判断には使用しないでください。推定不能や大きな誤差が起こり得る研究用コードです。

## 結論

- 安静・無発話・頭部をほぼ動かさない条件では、NIR映像から脈拍に近い周期成分を観測できる場合がある。
- 発話、表情、瞬き、頭部・身体運動は、脈波よりはるかに強い共通ピークを3カメラすべてに作る。
- 動きの強い区間を棄却すると誤出力は減るが、必要な場面ほど値を返せなくなる。
- 現状で考えられる用途は、会話や動きがほとんどないV睡のような限定条件での実験的観察まで。
- 日常的なVRChat中の心拍表示には、Apple Watchなどの専用センサーとPulsoidを使うほうが実用的。

2回の運動セッションでは、採用できた区間だけを見るとPulsoid最新値に対するMAEは1.81〜2.19 BPMでした。ただし、スクワットのセッションでは38%の窓を動作汚染として棄却しています。この数値を一般的な精度や運動中の測定性能として解釈することはできません。詳しくは [実験結果](docs/RESULTS.md) を参照してください。

## 開発ツールについて

本プロジェクトの開発には、AIコーディング支援ツールの **OpenAI Codexを使用** しました。コード実装、デバッグ、テスト、実験設計、ドキュメント整理の補助に利用しています。実機の操作、測定、運動セッション、安全判断、結果の最終的な解釈はプロジェクト作成者が行いました。

OpenAIは本プロジェクトの共同研究者、提携先、後援者または成果の検証主体ではありません。

## 名前と互換性

`ft-rPPG` は face tracking と remote photoplethysmography を表します。BPMは推定結果の単位であり、プロジェクト名からは外しました。

初期プロトタイプ名が `pt_bpm` だったため、Pythonモジュール名と従来CLIの `pt-bpm` は互換性のため残しています。新しいCLI名は `ft-rppg` です。

## 現在できること

- Npcap経由でPaperTrackerのface・left-eye・right-eye JPEGストリームを受動的に取得
- 通常の動画ファイル、Webカメラ、OpenCVが読めるURLを解析
- NIR/グレースケール輝度、Green、POS方式の切り替え
- 複数ROIからBPM候補、SNR、信頼度、ROI間一致度を算出
- 3カメラの候補を時間方向に融合し、動作汚染した窓を欠測として棄却
- Pulsoid WebSocketから参照BPMを取得して同じ時刻軸で比較
- 推定値とPulsoidを直近120秒のライブグラフに表示
- 映像、フレームtrace、融合結果を保存してオフライン再解析

## 対応状況

| 項目 | 状態 |
|---|---|
| PaperTracker 7.3.3 / Quest 3 Air | 実機確認済み |
| `papertracker:face` | 対応 |
| `papertracker:left-eye` / `right-eye` | 対応 |
| 動画ファイル / Webカメラ | 対応 |
| その他のフェイストラッキング機器 | 未実装 |
| 通常のVRChat利用中の安定測定 | 未達 |

他機器にも同じ考え方を適用できる可能性はありますが、映像ストリームへのアクセス方法、波長、露光制御、画角、フレームレートは機器ごとに異なります。「フェイストラッキング機器ならそのまま動く」という意味ではありません。

## 必要な環境

- Windows 10/11
- Python 3.11以上
- PaperTrackerライブ取得時: PaperTrackerとNpcap
- 参照値を表示する場合: Pulsoidアクセストークンと対応する心拍センサー

Npcap取得の仕組みと確認済みプロトコルは [PaperTracker映像取得](docs/PAPERTRACKER_CAPTURE.md) に記録しています。

## セットアップ

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\ft-rppg.exe papertracker-info
```

インストール後は `ft-rppg` と従来名の `pt-bpm` のどちらでもCLIを起動できます。以下では仮想環境を有効化せずに動かせる `.\.venv\Scripts\ft-rppg.exe` を使います。

## 録画せずライブ表示する

PaperTrackerを起動し、Airデバイスを接続してから実行します。

```powershell
.\scripts\monitor.ps1
```

白がPulsoid、黄が3カメラの参照非依存融合、緑・水色・紫がface・左目・右目の生推定です。信頼できない区間では黄色線を途切れさせ、現在値を `--` にします。起動直後の約20秒は動き量の基準を作るため静止してください。

`Q`、Esc、またはウィンドウを閉じると終了します。解析用の一時CSVは `.live` に作られますが終了時に削除され、動画・trace・結果は保存されません。

Pulsoidなしでも実行できます。

```powershell
.\scripts\monitor.ps1 -NoPulsoid
```

## 単一ストリームを解析する

faceカメラを60秒解析・録画する例です。

```powershell
.\.venv\Scripts\ft-rppg.exe analyze papertracker:face --mode gray `
  --duration 60 `
  --preview `
  --record data\face-60s.avi `
  --output results\face-60s.json `
  --csv results\face-60s.csv
```

左右の目カメラではソース名を変更します。

```powershell
.\.venv\Scripts\ft-rppg.exe analyze papertracker:left-eye --mode gray --duration 60
.\.venv\Scripts\ft-rppg.exe analyze papertracker:right-eye --mode gray --duration 60
```

Npcapを利用できない場合は、表示中のPaperTrackerプレビューをウィンドウから取得できます。ウィンドウを最小化せず、対象の追跡ページを開いてください。

```powershell
.\.venv\Scripts\ft-rppg.exe analyze papertracker-window --mode gray --duration 60
```

保存済み動画やWebカメラも解析できます。

```powershell
.\.venv\Scripts\ft-rppg.exe analyze data\recording.mp4 --mode gray --duration 60
.\.venv\Scripts\ft-rppg.exe analyze 0 --mode pos --duration 60 --preview
```

## Pulsoidを参照値として使う

`data:heart_rate:read` 権限を持つ個人利用用アクセストークンを、現在のPowerShellだけの環境変数へ設定します。トークンをコマンド行、設定ファイル、ログ、Issueへ直接記載しないでください。

```powershell
$pulsoidSecret = Read-Host "Pulsoid access token" -AsSecureString
$env:PULSOID_ACCESS_TOKEN = [System.Net.NetworkCredential]::new('', $pulsoidSecret).Password
```

測定終了後は現在のPowerShellから削除できます。

```powershell
Remove-Item Env:\PULSOID_ACCESS_TOKEN
```

Pulsoidの更新値は拍動時刻の正解ではありません。本プロジェクトでは候補選択には使わず、推定後の比較と表示だけに使います。

## 3カメラを実験収録する

face・左右目を同時収録し、終了後に融合します。既定では30秒安静、30秒運動、60秒回復の案内が表示されます。

```powershell
.\scripts\capture_all.ps1 -RunName movement-01
```

収録完了後、`results\<RunName>-fused.csv` と `results\<RunName>-fused.json` が生成されます。`reason=motion_contaminated` は誤ったBPMを返さないため意図的に欠測とした窓です。MAEだけでなく `availability_fraction` と棄却理由を必ず一緒に確認してください。

既存traceの再解析例です。

```powershell
.\.venv\Scripts\ft-rppg.exe fuse-traces `
  --face results\movement-02-face-trace.csv `
  --left-eye results\movement-02-left-eye-trace.csv `
  --right-eye results\movement-02-right-eye-trace.csv `
  --reference-pulsoid results\movement-02-pulsoid.csv `
  --csv results\movement-02-fused.csv `
  --output results\movement-02-fused.json
```

`--reference-pulsoid` は融合軌跡が決まった後の採点にだけ使用されます。

## 実装の概要

```text
PaperTracker JPEG streams ─┐
video / webcam ────────────┼─> ROI intensity traces
                           └─> spectral candidates
                                └─> cross-camera clustering
                                     └─> temporal path selection
                                          └─> motion rejection
                                               ├─> BPM / missing value
                                               └─> Pulsoid comparison
```

30秒窓を1秒ずつ更新し、各ROIの上位周波数候補を抽出します。3カメラで近い候補、時間的な連続性、変化速度、動き量を使って経路を選びます。強い動きや候補不一致は数値で埋めず欠測にします。

## ドキュメント

- [実験結果と最終評価](docs/RESULTS.md)
- [実験計画と評価方法](docs/EXPERIMENT.md)
- [PaperTracker映像取得とUDP形式](docs/PAPERTRACKER_CAPTURE.md)

## テスト

```powershell
.\.venv\Scripts\python.exe -m pytest
```

## データとプライバシー

顔・目のカメラ映像、脈拍、時刻情報は生体・個人データです。`data/`、`results/`、`.live/` は既定でGit管理対象外です。このリポジトリには実験の集計値だけを掲載し、生映像、フレームtrace、Pulsoid時系列は公開しません。

PaperTracker、VRChat、Apple Watch、PulsoidおよびOpenAI Codexは各権利者の製品・商標です。本プロジェクトは各社の公式プロジェクトではありません。
