# Third-party software in Focus

Focus itself is covered by the [LICENSE](LICENSE) file. The packages also contain the programs and libraries below, each under its own license. Their full license texts are in the `licenses` folder of this repository and of every package.

## FFmpeg

The macOS DMG contains the programs `ffmpeg` and `ffprobe`, version 9.1, licensed under the GNU General Public License version 3 or later ([licenses/GPL-3.0.txt](licenses/GPL-3.0.txt)). Focus runs them as separate programs. They are unmodified builds from [ffmpeg.martin-riedl.de](https://ffmpeg.martin-riedl.de/), made with `--enable-gpl --enable-version3` and without any nonfree parts.

Corresponding source code:

* FFmpeg 9.1: [ffmpeg.org/releases](https://ffmpeg.org/releases/)
* Build script, which downloads the source of every included library: [git.martin-riedl.de/ffmpeg/build-script](https://git.martin-riedl.de/ffmpeg/build-script)
* Versions of the included libraries (x264, x265, SVT-AV1, libvpx and others): [versions.txt](https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/versions.txt)

You may replace both programs with your own builds. They are in `Focus.app/Contents/Resources/bin`.

The Windows package contains no FFmpeg. If none is installed, Focus downloads one from [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) on first use.

## Libraries

| Component | License |
| :--- | :--- |
| Python | Python Software Foundation License |
| OpenCV (opencv-python, with its own FFmpeg libraries under LGPL 2.1) | Apache 2.0 |
| dlib | Boost Software License 1.0 |
| face_recognition, face_recognition_models | MIT |
| NumPy | BSD 3-Clause |
| Pillow | MIT-CMU |
| certifi | MPL 2.0 |
| Click | BSD 3-Clause |
| PySide6 and Qt 6 (Qt version of Focus only) | LGPL 3.0 |
| PyInstaller bootloader | GPL 2.0 or later with an exception for bundled programs |
| lbpcascade_animeface by nagadomi | MIT, the text is inside `models/lbpcascade_animeface.xml` |
