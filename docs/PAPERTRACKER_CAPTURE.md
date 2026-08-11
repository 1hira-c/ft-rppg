# PaperTracker映像取得の調査記録

調査日: 2026-08-10

## 検証環境で確認した構成

- PaperTracker: Release 7.3.3
- HMD: Oculus Meta Quest 3
- 入力: Air device / wireless
- 通信: AirデバイスからPCへUDP送信
- PaperTracker受信ポート: UDP 45454
- 多重化channel: `0=face`, `1=left-eye`, `2=right-eye`
- 映像: JPEG、グレースケール

PC・デバイスのIPアドレスと送信元ポートは環境固有情報のため掲載しません。実行時にはPaperTrackerの最新ログとローカルインターフェースから自動検出します。

根拠はPaperTrackerの設定、実行中ソケット、診断ログ、および同梱ファームウェア中の診断文字列です。設定や実行中プロセスには変更を加えていません。

## Npcapによる生映像分岐

PaperTracker画面の「データセット録画」はアルゴリズム改善用の表情収集であり、自由な連続動画レコーダーとしては利用できません。本プロジェクトではNpcapを利用し、PaperTrackerに届くパケットを受動的に複製します。UDP 45454へ別プロセスをbindしないため、PaperTrackerの受信を奪いません。

実機キャプチャから推定したvideo datagramの16バイトヘッダーは次のとおりです。公式に公開されたプロトコル仕様ではなく、バージョンによって変更される可能性があります。すべての複数バイト整数はbig endianです。

| Offset | Size | 内容 |
|---:|---:|---|
| 0 | 2 | magic `PT` |
| 2 | 1 | version (`1`) |
| 3 | 1 | message type (`1` = video) |
| 4 | 1 | channel (`0` face, `1` left-eye, `2` right-eye) |
| 5 | 1 | flags |
| 6 | 2 | frame ID |
| 8 | 2 | fragment count |
| 10 | 2 | fragment index |
| 12 | 2 | fragment payload length |
| 14 | 2 | reserved |

16バイト目以降の断片をfragment index順に連結すると、SOI `FF D8` からEOI `FF D9` までのJPEGになります。3チャンネルとも320×240であることを確認済みです。

```powershell
.\.venv\Scripts\ft-rppg.exe analyze papertracker:face --mode gray `
  --duration 60 --record data\face-60s.avi --csv results\face-60s.csv
```

Npcap APIは `src/pt_bpm/npcap_source.py` から直接呼び出します。Scapy、Wireshark、管理者権限は不要です。BPFフィルタを `src host <device-ip> and udp dst port 45454` に限定しています。

## ウィンドウ取得フォールバック

Npcapを利用できない環境では `papertracker-window` ソースを使えます。Windows `PrintWindow(PW_RENDERFULLCONTENT)` でPaperTrackerウィンドウだけを取得し、マゼンタ色のカメラプレビュー枠を自動検出します。デスクトップ全体や他ウィンドウは取得しません。PaperTrackerが最小化されていると利用できません。

## rPPG上の注意

Paper Tracker公式仕様はEye Tracker Airの940nm近赤外LEDを案内しており、同梱カメラファームウェアはグレースケールのみをサポートしています。そのためRGBの色差を使うPOS/CHROMではなく、NIR輝度の時間変化を使います。

口カメラでは唇そのものより、頬下部・鼻下・顎の皮膚領域が候補です。目カメラでは瞳孔・強膜・まつ毛を避け、眼窩周囲の皮膚を複数ROIに分けます。カメラと顔の相対位置は安定する一方、発話・瞬き・自動露光・JPEG量子化が心拍信号より大きな外乱になり得ます。
