# -*- coding: utf-8 -*-
r"""
液态玻璃：放进设置页

上一版我把它盖在登录表单上 —— 玻璃溢出、报纸字糊住输入框，
两个问题叠在一起，怎么看都难看。

这次放对位置：
  - 设置页没有表单压在玻璃上，冲突不存在
  - 用一张独立的演示卡展示效果，不改造现有控件
  - 三档切换（经典 / 液态·轻 / 液态·透）就在演示卡上方

范围
----
只在设置页生效，不碰登录页、不碰列表页。
"""
import io
import os
import re

SRC = r"D:\.shots\liquid.html"
ROOT = r"D:\dsh\VLSH"

demo = io.open(SRC, encoding="utf-8").read()
js = re.search(r"<script[^>]*>([\s\S]*?)</script>", demo).group(1)

# ---------------- 抽着色器
keep = ["VS_QUAD", "FS_COPY", "FS_BLUR", "FS_GLASS"]
progs = {}
for name in keep:
    m = re.search(r"var\s+%s\s*=\s*\[([\s\S]*?)\]\.join\('\\n'\);" % name, js)
    if m:
        progs[name] = m.group(0)

missing = [k for k in keep if k not in progs]
if missing:
    raise SystemExit("抽取失败: %s" % missing)

# ---------------- 抽背景函数
bg_names = ["bgNewspaper", "wrapText", "bgCubes", "bgLandscape", "hill"]
chunks = []
for fn in bg_names:
    i = js.find("function " + fn)
    if i < 0:
        raise SystemExit("缺函数: " + fn)
    depth = 0
    started = False
    j = i
    while j < len(js):
        if js[j] == "{":
            depth += 1
            started = True
        elif js[j] == "}":
            depth -= 1
            if started and depth == 0:
                j += 1
                break
        j += 1
    chunks.append(js[i:j])

shader_block = "\n\n".join(progs[k] for k in keep)
bg_block = "\n\n".join("  " + c.replace("\n", "\n  ") for c in chunks)

TEMPLATE = '''/* 液态玻璃 · WebGL2 折射
 *
 * 从单文件 demo 改写。原版是可拖动的实验台（17 个参数、三种背景、
 * 拖动缩放），这里缩成「一块放在设置页里的展示卡」：
 * 尺寸跟着卡片走，参数固定，不可拖动。
 *
 * 为什么用 WebGL：CSS 的 backdrop-filter 只能模糊 + 调色，
 * 做不了「边缘把画面推开」的折射。那是逐像素位移，只能上着色器。
 *
 * 降级：拿不到 webgl2 就返回 null，调用方直接不挂这一层。
 */
(function (global) {
  'use strict';

  __SHADERS__

  // bgNewspaper 依赖的填充词。上一版搬函数时漏了这个常量，
  // 运行时报 WORDS is not defined，而 catch 把错误吞了 ——
  // 排查了三轮才看到。
  var WORDS = ('light prism glass refract index surface bevel rim lens caustic edge'
      + ' layer tint blur blur sharp soft depth curve radius profile optical'
      + ' ambient sheen specular focus scatter medium clarity subtle polish')
      .split(' ');

  var P = {
    pow: 3.0,
    iters: 1,
    radius: 1.35,
    down: 0.5,
    noise: 0.06,
    fpow: 1.0,
    a: 0.70, b: 2.30, c: 5.20, d: 6.90,
    glowW: 0.30,
    glowB: 0.00,
    ge0: 0.06, ge1: 0.00,
    tint: 0.06
  };

  function init(opts) {
    var canvas = opts.canvas;
    var gl = canvas.getContext('webgl2', {
      alpha: true, antialias: false, depth: false, stencil: false,
      premultipliedAlpha: true, powerPreference: 'low-power'
    });
    if (!gl) return null;

    var rect = { x: 0, y: 0, w: 400, h: 260, r: 16 };
    var cssW = 1, cssH = 1, scale = 1;
    var running = true;
    var rafId = 0;
    var bgKind = opts.bgKind || 'newspaper';
    var lastErr = '';

    function compile(type, src) {
      var sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        var log = gl.getShaderInfoLog(sh);
        gl.deleteShader(sh);
        throw new Error('shader: ' + log);
      }
      return sh;
    }

    function program(vs, fs) {
      var p = gl.createProgram();
      gl.attachShader(p, compile(gl.VERTEX_SHADER, vs));
      gl.attachShader(p, compile(gl.FRAGMENT_SHADER, fs));
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
        throw new Error('link: ' + gl.getProgramInfoLog(p));
      }
      var u = {};
      var n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
      for (var i = 0; i < n; i++) {
        var info = gl.getActiveUniform(p, i);
        u[info.name] = gl.getUniformLocation(p, info.name);
      }
      return { p: p, u: u };
    }

    var copyP, blurP, glassP;
    try {
      copyP = program(VS_QUAD, FS_COPY);
      blurP = program(VS_QUAD, FS_BLUR);
      glassP = program(VS_QUAD, FS_GLASS);
    } catch (e) {
      lastErr = e.message;
      try { console.warn('[liquid-glass]', lastErr); } catch (e2) {}
      return null;
    }

    var vbo = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
    gl.bufferData(gl.ARRAY_BUFFER,
                  new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    var vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

    function drawQuad() { gl.drawArrays(gl.TRIANGLES, 0, 3); }

    function makeTarget(w, h) {
      w = Math.max(1, Math.round(w));
      h = Math.max(1, Math.round(h));
      var tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0,
                    gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      var fb = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0,
                              gl.TEXTURE_2D, tex, 0);
      return { fb: fb, tex: tex, w: w, h: h };
    }

    function dropTarget(t) {
      if (!t) return;
      try { gl.deleteFramebuffer(t.fb); gl.deleteTexture(t.tex); } catch (e) {}
    }

    function uploadCanvas(cv) {
      var tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA,
                    gl.UNSIGNED_BYTE, cv);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      return { tex: tex, w: cv.width, h: cv.height };
    }

  __BGFUNCS__

    var bgCache = {};

    function buildBackground(kind) {
      if (bgCache[kind]) return bgCache[kind];
      var cv = kind === 'cubes' ? bgCubes()
             : kind === 'landscape' ? bgLandscape()
             : bgNewspaper();
      bgCache[kind] = uploadCanvas(cv);
      return bgCache[kind];
    }

    var bg = buildBackground(bgKind);
    var scene = makeTarget(2, 2);
    var blurA = makeTarget(2, 2);
    var blurB = makeTarget(2, 2);

    function resize() {
      var cw = canvas.clientWidth || 2;
      var ch = canvas.clientHeight || 2;
      var s = Math.min(window.devicePixelRatio || 1, 2);
      var maxPixels = 2000000;
      if (cw * ch * s * s > maxPixels) s = Math.sqrt(maxPixels / (cw * ch));
      cssW = cw; cssH = ch; scale = s;
      canvas.width = Math.max(1, Math.round(cw * s));
      canvas.height = Math.max(1, Math.round(ch * s));
      dropTarget(scene);
      scene = makeTarget(canvas.width, canvas.height);
      rebuildBlurTargets();
    }

    function rebuildBlurTargets() {
      var w = Math.max(1, Math.round(canvas.width * P.down));
      var h = Math.max(1, Math.round(canvas.height * P.down));
      dropTarget(blurA); dropTarget(blurB);
      blurA = makeTarget(w, h);
      blurB = makeTarget(w, h);
    }

    function blurStep(dst, srcTex, sw, sh, dx, dy) {
      gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fb);
      gl.viewport(0, 0, dst.w, dst.h);
      gl.useProgram(blurP.p);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, srcTex);
      gl.uniform1i(blurP.u.u_tex, 0);
      gl.uniform2f(blurP.u.u_src, sw, sh);
      gl.uniform1f(blurP.u.u_radius, P.radius);
      gl.uniform2f(blurP.u.u_dir, dx, dy);
      drawQuad();
    }

    function render() {
      var W = canvas.width, H = canvas.height;

      gl.bindFramebuffer(gl.FRAMEBUFFER, scene.fb);
      gl.viewport(0, 0, scene.w, scene.h);
      gl.disable(gl.BLEND);
      gl.useProgram(copyP.p);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, bg.tex);
      gl.uniform1i(copyP.u.u_tex, 0);
      gl.uniform1f(copyP.u.u_cover, 1);
      gl.uniform2f(copyP.u.u_screen, scene.w, scene.h);
      gl.uniform2f(copyP.u.u_texRes, bg.w, bg.h);
      drawQuad();

      var srcTex = scene.tex, srcW = scene.w, srcH = scene.h;
      gl.useProgram(blurP.p);
      gl.uniform1i(blurP.u.u_tex, 0);
      gl.uniform1f(blurP.u.u_radius, P.radius);
      for (var i = 0; i < P.iters; i++) {
        blurStep(blurA, srcTex, srcW, srcH, 1, 0);
        blurStep(blurB, blurA.tex, blurA.w, blurA.h, 0, 1);
        srcTex = blurB.tex; srcW = blurB.w; srcH = blurB.h;
      }

      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, W, H);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

      gl.useProgram(glassP.p);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, srcTex);
      gl.uniform1i(glassP.u.u_blur, 0);

      var cx = rect.x + rect.w * 0.5;
      var cy = rect.y + rect.h * 0.5;
      gl.uniform4f(glassP.u.u_rect,
                   cx * scale, (cssH - cy) * scale,
                   rect.w * 0.5 * scale, rect.h * 0.5 * scale);
      gl.uniform2f(glassP.u.u_res, W, H);

      gl.uniform1f(glassP.u.u_pow, P.pow);
      gl.uniform1f(glassP.u.u_fpow, P.fpow);
      gl.uniform1f(glassP.u.u_a, P.a);
      gl.uniform1f(glassP.u.u_b, P.b);
      gl.uniform1f(glassP.u.u_c, P.c);
      gl.uniform1f(glassP.u.u_d, P.d);
      gl.uniform1f(glassP.u.u_glowW, P.glowW);
      gl.uniform1f(glassP.u.u_glowB, P.glowB);
      gl.uniform1f(glassP.u.u_ge0, P.ge0);
      gl.uniform1f(glassP.u.u_ge1, P.ge1);
      gl.uniform1f(glassP.u.u_noise, P.noise);
      gl.uniform1f(glassP.u.u_tint, P.tint);
      drawQuad();
    }

    var lastT = 0;

    function frame(t) {
      if (!running) return;
      lastT = t;
      try { render(); } catch (e) {
        lastErr = e.message;
        running = false;
        return;
      }
      rafId = requestAnimationFrame(frame);
    }

    function start() {
      if (rafId) return;
      running = true;
      rafId = requestAnimationFrame(frame);
    }

    function stop() {
      running = false;
      if (rafId) cancelAnimationFrame(rafId);
      rafId = 0;
    }

    resize();
    start();

    return {
      setRect: function (r) {
        rect.x = r.x; rect.y = r.y;
        rect.w = r.w; rect.h = r.h;
        if (r.r != null) rect.r = r.r;
      },
      setParam: function (k, v) {
        if (P[k] == null) return;
        P[k] = v;
        if (k === 'down' || k === 'radius') rebuildBlurTargets();
      },
      start: start,
      stop: stop,
      resize: resize,
      error: function () { return lastErr; },
      destroy: function () {
        stop();
        dropTarget(scene); dropTarget(blurA); dropTarget(blurB);
        try { gl.getExtension('WEBGL_lose_context').loseContext(); } catch (e) {}
      }
    };
  }

  global.LiquidGlass = { init: init };
})(window);
'''

out = (TEMPLATE.replace("__SHADERS__", shader_block)
               .replace("__BGFUNCS__", bg_block))

io.open(os.path.join(ROOT, "liquid-glass.js"), "w",
        encoding="utf-8", newline="\n").write(out)
print("liquid-glass.js 已重建（%d 行）" % len(out.split("\n")))
