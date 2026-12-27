import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dashboard'))
import hearings

HEADER = """| # | 質問 | 相手 | 優先 | 状態 | 回答・メモ |
|---|---|---|---|---|---|
"""


class HearingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.file = self.repo / 'questions.md'
        self.config = {'file': self.file.name, 'aliases': ['担当者']}

    def test_all_pending_sorted_and_escaped(self):
        self.file.write_text(HEADER + r"""| **分類** | | | | | |
| 1 | 対象外 | 担当者 | A | 回答済 | 暫定案 |
| 2 | 対象外 | 担当者 | B | 不要 | |
| 3 | 表示\|選択 | 他 | C | 未 | **暫定案** |
| #4 | <script>危険 | 他・担当者 | A | 保留 | 【仮】 |
| 5 | 例 | 他 | B | 質問中 | |
""" + ''.join(f'| {i} | 例 | 他 | C | 未回答 | |\n' for i in range(6, 26)))
        page = hearings.render(self.repo, self.config)
        self.assertEqual(page.count('<details data-who='), 23)
        self.assertIn('<details class="all-questions"><summary>未決の全23件', page)
        self.assertIn('2件</b><span>うち仮決めあり', page)
        self.assertIn('1件</b><span>自分宛ての優先度A', page)
        self.assertNotIn('対象外', page)
        self.assertNotIn('<script>危険', page)
        self.assertIn('表示|選択', page)
        self.assertLess(page.index('#4<'), page.index('#5<'))
        self.assertLess(page.index('#5<'), page.index('#25<'))
        self.assertLess(page.index('#25<'), page.index('#3<'))

    def test_disabled_missing_invalid_and_complete(self):
        self.assertEqual(hearings.render(self.repo, None), '')
        self.assertIn('集計できません', hearings.render(self.repo, self.config))
        row = '| 1 | 例 | 他 | A | 回答済 | |\n'
        self.file.write_text(HEADER + row * 2)
        self.assertIn('集計できません', hearings.render(self.repo, self.config))
        self.file.write_text(HEADER + row)
        self.assertIn('未決の質問はありません', hearings.render(self.repo, self.config))

    def test_queue_links_by_hearing_renders_clickable_qids_and_filter(self):
        self.file.write_text(
            HEADER
            + '| 10 | 権限の範囲 | 担当者 | A | 未回答 | 暫定案：管理者のみ |\n'
            + '| 20 | 関連なし質問 | 担当者 | B | 未回答 | |\n',
            encoding='utf-8',
        )
        qlinks = hearings.extract_queue_links_by_hearing(
            nxt=['- Q12 #10 の権限チェックを実装する'],
            stopped=['- Q11 #10 の仕様待ちで保留'],
            done=['- Q09 #10 の仮実装を完了'],
            done_view={
                'items': [{'id': 'Q09'}],
                'publish_pending_items': [],
                'related_by_hearing': {'10': ['Q09']},
            },
        )
        self.assertEqual([x['id'] for x in qlinks[10]], ['Q09', 'Q11', 'Q12'])
        self.assertEqual([x['label'] for x in qlinks[10]], ['仮完了', '止めた', '次にやる'])
        page = hearings.render(self.repo, self.config, queue_links_by_hearing=qlinks)
        self.assertIn('関連：Q09・Q11・Q12', page)
        self.assertIn('関連キュー（3件）', page)
        self.assertIn('class="qid"', page)
        self.assertIn('data-key="hasQueue"', page)
        self.assertIn('data-has-queue="yes"', page)
        self.assertIn('data-has-queue="no"', page)


if __name__ == '__main__':
    unittest.main()
