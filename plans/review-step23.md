# 作る順の2・3 のレビュー（12/12、Opus 1回目）

対象：コミットしていない差分（bin/agent-relay・bin/relay-ops・templates/config）。行番号はその差分のもの。

## 止める（コミットの前に直す）

| # | 場所 | 起きること | 確かめ | 直し方の案 |
|---|---|---|---|---|
| 1 | agent-relay L501-515・L826・L1185 | VERIFY に落ちても、rebase したコミットはレーンの枝に残る。そのあと起こし直しが落ちる（使用量の上限など）か、stop の印・kill で止まると fix_priority が消える。次の取り込みはレーンの枝を「main の子孫」と見て、VERIFY を流さずに ff する。VERIFY に落ちたコードが main に入る | 推論 | 「VERIFY 待ち」の印を lanes/N に置き、取り込みが通るまで消さない（または会話が終わったときの merge-base を残し、違えば必ず VERIFY） |
| 2 | L692-693 → L793 → clear_lane | 起こし直しが rebase の途中で STOP すると、そのまま stash create で退避する。まだ載っていないコミットは stopped の枝に入らない。そのあと clear_lane が枝を main に戻すので、そのコミットは reflog にしか残らない | 試して確かめた | STOP のときも退避の前に rebase を abort する |
| 3 | relay-ops L600・L620 | git の出力を `text=True` で読むので、UTF-8 でないバイトで例外になる。例外の終了コード 1 は「変わっていない」と同じ扱いで、レビューを求めない（危ない向き） | 試して確かめた（0xff で rc=1） | 例外は「変わった」として扱う。errors="replace" も使う |
| 4 | L621-626 | 一時退避した未コミットの残りを、起こし直しの前に作業ツリーへ戻している。そのため指示どおりに `git rebase main` すると git が断る。会話が残りをコミットすると、それが main に入る（review-step1 の「残りは leftover へ」と食い違う） | git の挙動は試した | 起こし直しの前に残りを戻さない |
| 5 | L640-641・L659・L691-737 | 元の state が「STOP: 要承認」でも、1行目を捨てて「CONTINUE で終わる」よう指示している。起こし直しが CONTINUE で終わると、承認待ちが消えて項目が済みになる | 推論 | 元の1行目を覚えておき、起こし直しのあとに戻す |
| 6 | L640-641・L824-826・L947・L1108 | 起こし直しが落ちる（rc=4）と、消した state の申し送り（PUBLISH など）が失われる。fix_logs を空にしないので、次の後始末で usage.tsv に起こし直しの行が二重に入る | 推論 | 申し送りを残す／書いたら fix_logs を空にする |
| 7 | L1132・L1139・L1183、relay-ops active_lanes | LANES を 2→1 に戻すと lanes/2 の HOLD を見ない。残った項目はいつまでも動いている扱いで、select が wait を返し続ける | 推論 | 起動のとき、LANES を超える lanes/N に項目・HOLD があれば断る |
| 8 | L768 | 取り込んだあとに leftover の枝を作れなくても、知らせに書くだけで HOLD にしない。sha はどの枝にも結ばれず、gc で消えうる | 推論 | HOLD にする |

## 捨てる

- 9 L496：flock の失敗。手元のファイルの flock は失敗しない
- 10 L579：has_fixed が起動し直しで 0 に戻る。全体の上限6で止まる
- 11 L1051：知らせの件名がほかのレーンのコミットになりうる。見た目だけ
- 12 L1054-1074：要承認の知らせに stopped の枝が出ない。まれで、枝は残る

## 設計（このまま進める）

- 13 VERIFY を merge.lock の中で流す：設計書どおり「測ってから決める」。作る順の4で、待ち時間を記録する

## 次

1〜8 を直したら、直した差分とその影響が及ぶ所だけを、新しい Opus にもう一度レビューしてもらう（2回目）。2回目でも止めるが出たら、直し続けずに人に相談する。

## 2回目のレビュー（12/12、Opus）

1〜3・5〜8 は直った。4 は一部（下の A）。

### 止める

- A（試して確かめた）：直し4で未コミットの残りを lanes/N/temp_stash にだけ置くようにしたが、run_lane_worker の `STOP*)` の道と「コミット0件で残りだけ」の道は temp_stash を見ない。本体がコミット＋残りで CONTINUE → 一時退避して取り込み・衝突 → 起こし直しが落ちる（rc=4）→ 再開した会話が STOP、の順で、save_to_branch はコミットだけを stopped に退避し、clear_lane が temp_stash を消す。残りはどの ref からもたどれない（git fsck で unreachable）。
  - 直し方の案：STOP とコミット0件の道でも、temp_stash があれば作業ツリーに戻してから退避する（commit_and_merge_phase の失敗の道と同じ扱い）。戻せなければ HOLD
  - 合わせて：resume の会話への指示の「作業ツリーに残りがある」を、temp_stash に隠れていて見えない今の作りに合わせて直す

### 捨てる

- B：temp_stash があるときに作業ツリーにまた残りができると HOLD。まれな異常の道を HOLD にする方針どおり
- C：write_leftover_hold の直後・reap の前に本体が落ちると、再起動で finish-lane が流れない。親が落ちる短い間だけ
- D：起こし直しの回数の上限などで STOP になると、元の「STOP: 要承認」に戻らない。どのみち止まり、stopped の枝は残る

## A の直し（12/12、Claude Code で直した）と3回目のレビュー（Opus、直した所だけ）

- 直し：restore_temp_stash を足し、run_lane_worker の STOP の道とコミット0件の道で、退避の前に temp_stash を作業ツリーへ戻す（戻せなければ HOLD）。resume の指示に「コミットしなかった変更は退避してある。作り直さない」を足した
- 確かめ：2回目のレビューの再現（衝突 → 起こし直しが落ちる → 再開した会話が STOP）で、未コミットの残りがレーンのコミットと一緒に relay/stopped に入る。test_step23.py・test_step1.py とも通過
- 3回目のレビュー：A は直っている。止める0件
- 捨てる：stash apply がぶつかると衝突の印が残ったまま HOLD（sha と branch のコマンドは HOLD に書いてあり作業は失われない）／resume の指示の「relay/leftover に残す」は STOP なら stopped（文言だけ）／コミット0件の道で rebase の取り消しをしない（前から・まれ）／phase=merged から leftover を作るまでに落ちると temp_stash が消える（前から・ごく短い隙間）
