# Third-party software in Content Factory for macOS

The distribution includes Remotion 4.0.520. The Remotion license is included at
`montage/node_modules/remotion/LICENSE.md`.
[Remotion 4.0.520 source and license](https://github.com/remotion-dev/remotion/tree/v4.0.520).

The Remotion compositor packages include FFmpeg n7.1 and its libraries under the
GNU General Public License, version 2 or later. A copy of the license is included
as `FFmpeg-COPYING.GPLv2` in this directory.
[Remotion 4.0.520 acknowledgements](https://github.com/remotion-dev/remotion/blob/v4.0.520/packages/docs/docs/acknowledgements.mdx).

- FFmpeg source at the n7.1 tag. [FFmpeg source](https://github.com/FFmpeg/FFmpeg/tree/n7.1).
- Remotion's macOS build recipes, patches and linked library source references.
  [Build source at `39ddfbb2`](https://github.com/remotion-dev/rust-ffmpeg-splitter/tree/39ddfbb2283857327c5f31635059c399eaab7b4c).
- Upstream record identifying the build revision and macOS CI run used for these binaries.
  [Binary provenance](https://github.com/remotion-dev/rust-ffmpeg-sys/blob/e20f3b7d15db0386e1ab62cb107ca6bab0cd79ae/zips/SOURCE.md).

Node.js and Python notices are included in `Node.txt` and the `Python` folder.
PyYAML, publicsuffixlist and certifi include their licenses in the corresponding
`.dist-info/licenses` directories under the Python runtime's `site-packages`.
