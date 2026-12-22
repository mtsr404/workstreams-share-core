"""チケットに添えた動画が、本人の画面で再生できる形 (符号化の方式・画素の形式・長さ) かを、チケットを出す前に調査する (coord_common.video_playable_errors)。
再生できない動画は出してから気づいても遅いので、出す前の検査で止める。レイヤーが足す動画の決まりは、そのレイヤーの側のテストで確認する"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class VideoPlayable(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.mp4, self.webm, self.mov = (os.path.join(d.name, f'clip-a.{e}') for e in ('mp4', 'webm', 'mov'))
        for p in (self.mp4, self.webm, self.mov):
            open(p, 'wb').write(b'x')

    def check(self, item, info=('h264', 'yuv420p', 6.5), gif=True):
        return cc.video_playable_errors(item, probe=lambda p: info, gif=lambda p: gif, level=lambda p: 41, failed={})

    def test_playable_mp4_passes(self):
        self.assertEqual(self.check({'open': [{'path': self.mp4}]}), [])
        self.assertEqual(self.check({'options': [{'label': '案 1', 'video': self.mp4}]}), [])

    def test_same_video_in_two_formats_is_refused(self):
        errs = self.check({'open': [{'path': self.mp4}, {'path': self.webm}]})
        self.assertTrue(errs and '同じ動画を 2 本' in errs[0], errs)

    def test_codec_the_viewer_cannot_play_is_refused(self):
        for info in (('hevc', 'yuv420p', 6.5), ('h264', 'yuv444p', 6.5), None, ('h264', 'yuv420p', 0.0)):
            errs = self.check({'open': [{'path': self.mov}]}, info=info)
            self.assertTrue(errs and errs[0].startswith(cc.VIDEO_CHECK_MARK) and 'libx264' in errs[0], info)

    def test_video_that_cannot_become_a_gif_is_refused(self):
        errs = self.check({'open': [{'path': self.mp4}]}, gif=False)
        self.assertTrue(errs and 'GIF' in errs[0], errs)

    def test_missing_file_and_no_video(self):
        self.assertTrue(self.check({'open': [{'path': '/no/clip-z.mp4'}]}))
        self.assertEqual(self.check({'open': [{'path': '/tmp/still-a.png'}]}), [])

    def test_level_the_phone_cannot_decode_is_refused(self):
        item = {'open': [{'path': self.mp4}]}
        ok = cc.video_playable_errors(item, probe=lambda p: ('h264', 'yuv420p', 6.5), gif=lambda p: True, level=lambda p: 41, failed={})
        self.assertEqual(ok, [])
        errs = cc.video_playable_errors(item, probe=lambda p: ('h264', 'yuv420p', 6.5), gif=lambda p: True, level=lambda p: 52, failed={})
        self.assertTrue(errs and errs[0].startswith(cc.VIDEO_CHECK_MARK) and 'level 5.2' in errs[0], errs)

    def test_video_that_failed_on_the_phone_is_refused_until_remade(self):
        """スマホのアプリが流せなかったと通知した動画は、作り直す (内容が変わる) まで付けさせない
        (形式の検査を通った動画でも、画面で流せないことがある)"""
        import json
        import time
        import coord_open
        dash = os.path.dirname(self.mp4)
        row = {'t': time.time(), 'at': '2015-03-10 08:40:12', 'path': self.mp4, 'ok': False, 'how': 'phone-video', 'code': 502,
               'error': 'MEDIA_ERR_SRC_NOT_SUPPORTED', 'file': coord_open.file_print(self.mp4)}
        coord_open.record_open(dash, row)
        coord_open.record_open(dash, {**row, 'path': self.webm, 'how': 'file'})  # 開くボタンの失敗は動画の検査に入れない
        failed = coord_open.video_failures(dash)
        self.assertEqual(list(failed), [self.mp4])
        errs = cc.video_playable_errors({'open': [{'path': self.mp4}]}, probe=lambda p: ('h264', 'yuv420p', 6.5), gif=lambda p: True,
                                        level=lambda p: 41, failed=failed)
        self.assertTrue(errs and '流せなかった' in errs[0] and 'MEDIA_ERR_SRC_NOT_SUPPORTED' in errs[0], errs)
        with open(self.mp4, 'wb') as f:
            f.write(b'remade')  # 作り直した
        self.assertEqual(coord_open.video_failures(dash), {})
        with open(os.path.join(dash, coord_open.OPEN_LOG)) as f:
            self.assertEqual(len([json.loads(x) for x in f]), 2)

    def test_real_ffprobe_on_a_real_h264(self):
        """ffmpeg で作った h264 の動画は、実際の ffprobe と GIF への変換を通しても受かる (ffmpeg が無ければ何もしない)"""
        import shutil
        import subprocess
        if not shutil.which('ffmpeg'):
            return
        out = os.path.join(os.path.dirname(self.mp4), 'made.mp4')
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=256x144:rate=8', '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                        out], check=True)
        self.assertEqual(cc.probe_video(out)[:2], ('h264', 'yuv420p'))
        self.assertTrue(0 < cc.probe_h264_level(out) <= cc.PHONE_H264_LEVEL_MAX)
        self.assertEqual(cc.video_playable_errors({'open': [{'path': out}]}), [])


class FrozenVideo(unittest.TestCase):
    """画面の大半が止まったままの動画 (表が出る前に撮った等) には、出す前に注意を出す (止めない)"""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.mp4 = os.path.join(d.name, 'clip-b.mp4')
        open(self.mp4, 'wb').write(b'x')
        self.item = {'open': [{'path': self.mp4}]}

    def warn(self, length, still):
        return cc.frozen_video_warnings(self.item, probe=lambda p: ('h264', 'yuv420p', length), frozen=lambda p: still)

    def test_half_or_more_still_is_warned(self):
        got = self.warn(30.0, 15.0)
        self.assertEqual(len(got), 1)
        self.assertIn('30 秒のうち 15 秒', got[0])

    def test_moving_short_or_unreadable_is_quiet(self):
        for length, still in ((30.0, 9.0), (3.5, 3.5), (30.0, None)):
            self.assertEqual(self.warn(length, still), [], (length, still))

    def test_real_ffmpeg_counts_a_still_clip(self):
        import shutil
        import subprocess
        if not shutil.which('ffmpeg'):
            return
        base = os.path.dirname(self.mp4)
        still, moving = os.path.join(base, 'plain.mp4'), os.path.join(base, 'bars.mp4')
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=gray:s=128x96:d=7:r=10', '-pix_fmt', 'yuv420p', still], check=True)
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=s=128x96:d=7:r=10', '-pix_fmt', 'yuv420p', moving], check=True)
        self.assertGreater(cc.frozen_seconds(still), 4)
        self.assertLess(cc.frozen_seconds(moving), 2)


if __name__ == '__main__':
    unittest.main()
