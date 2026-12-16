"""Write the Windows "Details" metadata (shown in the exe's Properties) for PyInstaller."""
import sys

version = sys.argv[1]                      # e.g. "1.19"
parts = [int(p) for p in version.split(".")] + [0, 0, 0]
nums = tuple(parts[:4])
print(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'bouse'),
      StringStruct('FileDescription', 'bouse {version}: your phone is a mouse'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'bouse'),
      StringStruct('OriginalFilename', 'bouse-{version}.exe'),
      StringStruct('ProductName', 'bouse'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)""")
