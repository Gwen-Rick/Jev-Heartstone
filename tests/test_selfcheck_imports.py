import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

import selfcheck


class DependencyIsolationTests(unittest.TestCase):
    def test_timeout_is_failure_for_both_dependencies(self):
        with patch.object(selfcheck.subprocess, 'run', side_effect=subprocess.TimeoutExpired('probe',60)):
            result=selfcheck._isolated_ocr_imports()
        self.assertTrue(all('TimeoutExpired' in result[name] for name in ('paddleocr','paddle')))

    def test_invalid_probe_output_is_not_reported_as_success(self):
        with patch.object(selfcheck.subprocess, 'run', return_value=types.SimpleNamespace(
                returncode=0,stdout='__HS_OCR_IMPORTS__={}',stderr='')):
            result=selfcheck._isolated_ocr_imports()
        self.assertTrue(all('ValueError' in result[name] for name in ('paddleocr','paddle')))

    def test_ocr_probe_uses_external_click_and_keeps_parent_module(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'click.py').write_text('command = 42\n',encoding='utf8')
            for name in ('paddleocr','paddle'):
                (root/(name+'.py')).write_text(
                    'import click\nassert click.command == 42\nprint("library diagnostic")\n',encoding='utf8')
            project_click=types.ModuleType('click')
            with patch.dict(os.environ,{'PYTHONPATH':str(root)}), patch.dict(sys.modules,{'click':project_click}):
                result=selfcheck._isolated_ocr_imports()
                self.assertEqual(result,{'paddleocr':None,'paddle':None})
                self.assertIs(sys.modules['click'],project_click)

    def test_import_failure_reported_without_hiding_other_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'paddleocr.py').write_text('raise ValueError("numpy.dtype size changed")\n',encoding='utf8')
            (root/'paddle.py').write_text('',encoding='utf8')
            with patch.dict(os.environ,{'PYTHONPATH':str(root)}):
                result=selfcheck._isolated_ocr_imports()
            self.assertIn('ValueError: numpy.dtype size changed',result['paddleocr'])
            self.assertIsNone(result['paddle'])

    def test_default_dependency_check_uses_isolated_result(self):
        specs=tuple(s for s in selfcheck.DEPENDENCIES if s['dist'][0] in ('paddleocr','paddlepaddle'))
        with patch.object(selfcheck,'DEPENDENCIES',specs), patch.object(selfcheck,'_isolated_ocr_imports',
                return_value={'paddleocr':None,'paddle':None}):
            result=selfcheck.dependency_items(version_reader=lambda d:'test',pins={})
        self.assertEqual([item['status'] for item in result],['ok','ok'])


if __name__=='__main__': unittest.main()
