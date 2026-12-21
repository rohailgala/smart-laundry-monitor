import unittest
import csv
from pathlib import Path
import tempfile
from bridge import parse_row, SessionRecording


class ParsingTests(unittest.TestCase):
    def test_detector_row(self):
        row = parse_row('1000,123.45,130.00,CHECKING_END,20,1')
        self.assertEqual(row['quiet_s'], 20)
        self.assertTrue(row['valid'])

    def test_invalid_window_is_not_quiet_evidence(self):
        row = parse_row('1000,,,SENSOR_ERROR,0,0')
        self.assertFalse(row['valid'])
        self.assertIsNone(row['rms'])

    def test_v4_elapsed_time_and_legacy_compatibility(self):
        self.assertEqual(parse_row('40000,200,200,RUNNING,0,1,30')['load_elapsed_s'],30)
        self.assertIsNone(parse_row('1000,50,,MONITORING,0,1,')['load_elapsed_s'])
        self.assertNotIn('load_elapsed_s',parse_row('1000,50,,MONITORING,0,1'))
        for elapsed in ('-1','nan','1.5','41'):
            self.assertIsNone(parse_row('40000,200,200,RUNNING,0,1,'+elapsed))

    def test_capture_and_noise_rejected(self):
        for line in ('1000,23,-42,16000,1', '# event=DONE', '\ufffd\ufffd',
                     '1,nan,2,RUNNING,0,1', '1,2,3,AVAILABLE,0,1',
                     '1,2,3,RUNNING,-1,1', '1,2,3,RUNNING,0,2'):
            self.assertIsNone(parse_row(line), line)

    def test_recording_is_flushed_and_sessions_are_separate(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            recorder=SessionRecording(directory)
            try:
                recorder.record('first',parse_row('40000,200,200,RUNNING,0,1,30'))
                first=next(Path(directory).glob('*.csv'))
                with first.open(newline='',encoding='utf-8') as f:
                    self.assertEqual(next(csv.DictReader(f))['load_elapsed_s'],'30')
                recorder.record('second',parse_row('1000,,,SENSOR_ERROR,0,0,'))
                self.assertEqual(len(list(Path(directory).glob('*.csv'))),2)
            finally:
                recorder.close()


if __name__ == '__main__':
    unittest.main()
