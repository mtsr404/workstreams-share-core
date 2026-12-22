"""担当を閉じるときにチケットが開くファイルを控え、 worktree が消えた後に見回りが元へ戻す (coord_keep)。
worktree を消すと、閉じたチケットの資料・動画が開けなくなり、作業メモはバージョン管理の外なので取り戻せない"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_keep as ck  # noqa: E402


class KeepItemFiles(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = os.path.realpath(d.name)
        self.coord = os.path.join(self.root, 'coord')
        self.wt = os.path.join(self.root, 'worktrees', 'child-a')
        self.doc_dir = os.path.join(self.wt, '.scratch', 'deck')
        os.makedirs(self.doc_dir)
        os.makedirs(self.coord)
        self.page = os.path.join(self.doc_dir, 'index.html')
        self.video = os.path.join(self.doc_dir, 'story.mp4')
        for p in (self.page, self.video):
            open(p, 'w').write('x')
        self.state = {'questions': [
            {'id': 'q1', 'child': 'child-a', 'status': 'closed', 'open': [{'kind': 'file', 'path': self.page}],
             'why': f'動画は file://{self.video}#t3 にある'},
            {'id': 'q2', 'child': 'child-b', 'status': 'closed', 'open': [{'kind': 'file', 'path': self.page}]},
        ]}

    def test_keeps_whole_folder_of_child_items(self):
        dirs, files = ck.keep_child_files(self.state, 'child-a', self.coord)
        self.assertEqual(dirs, 1)
        self.assertTrue(os.path.isfile(ck.kept_path(self.coord, self.page)))
        self.assertTrue(os.path.isfile(ck.kept_path(self.coord, self.video)))  # 本文の中の道 (file:// と #) も拾う

    def test_other_child_items_are_not_kept(self):
        self.assertEqual(ck.keep_child_files(self.state, 'child-c', self.coord), (0, 0))

    def test_files_inside_coord_are_not_copied(self):
        inner = os.path.join(self.coord, 'notes.html')
        open(inner, 'w').write('x')
        state = {'questions': [{'id': 'q3', 'child': 'child-a', 'open': [{'path': inner}]}]}
        self.assertEqual(ck.keep_child_files(state, 'child-a', self.coord), (0, 0))

    def test_restores_after_worktree_removed(self):
        ck.keep_child_files(self.state, 'child-a', self.coord)
        shutil.rmtree(self.wt)
        restored = ck.restore_missing(self.state, self.coord)
        self.assertIn(self.page, restored)
        self.assertTrue(os.path.isfile(self.page) and os.path.isfile(self.video))

    def test_no_restore_without_copy(self):
        shutil.rmtree(self.wt)
        self.assertEqual(ck.restore_missing(self.state, self.coord), [])
        self.assertFalse(os.path.exists(self.page))

    def test_existing_files_left_alone(self):
        ck.keep_child_files(self.state, 'child-a', self.coord)
        self.assertEqual(ck.restore_missing(self.state, self.coord), [])


if __name__ == '__main__':
    unittest.main()
