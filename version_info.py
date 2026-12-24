"""Write the name and version that Windows shows for ClaWus.exe (alerts, Task Manager, Properties).

python version_info.py build/version.txt    then PyInstaller --version-file build/version.txt
"""
import sys
from pathlib import Path

import collectors


def text(version=collectors.VERSION):
    numbers = (*map(int, version.split('.')), 0, 0, 0)[:4]
    names = {'FileDescription': 'ClaWus', 'ProductName': 'ClaWus', 'InternalName': 'ClaWus',
             'OriginalFilename': 'ClaWus.exe', 'FileVersion': version, 'ProductVersion': version}
    strings = ', '.join(f'StringStruct({k!r}, {v!r})' for k, v in names.items())
    return (f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0, "
            "OS=0x40004, fileType=1, subtype=0, date=(0, 0)), kids=[StringFileInfo([StringTable('040904B0', "
            f"[{strings}])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n")


if __name__ == '__main__':
    target = Path(sys.argv[1])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text(), encoding='utf-8')
