第三方组件说明
================================================

本目录下的代码属于第三方开源项目，各自遵循原有许可证。
VLSH 只是把它们本地打包，以便离线使用。

  vendor/katex/          KaTeX         MIT
  vendor/highlight/      highlight.js  11.11.1  BSD-3-Clause
  vendor/mermaid/        Mermaid       MIT

为什么单独放这个文件
--------------------
这三个 .min.js / .min.css 都是压缩产物，文件头里没有保留许可证声明
（压缩时被删掉了）。打包分发时不带许可证声明不符合这些项目的条款，
所以在旁边放一份说明。

全量许可证文本见各项目主页：

  KaTeX        https://github.com/KaTeX/KaTeX/blob/main/LICENSE
  highlight.js https://github.com/highlightjs/highlight.js/blob/main/LICENSE
  Mermaid      https://github.com/mermaid-js/mermaid/blob/develop/LICENSE

highlight.js 的版本号可以在 vendor/highlight/highlight.min.js 的前几行
读到（"Highlight.js v11.11.1"）。KaTeX 和 Mermaid 的压缩产物里没有留
版本号，需要的话看下载记录或各项目 release 页。
