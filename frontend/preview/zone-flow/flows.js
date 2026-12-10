// 확인 화면(index.html)의 '동작' 묶음 — 모양(그리기)은 index.html, 동작·데이터는 이 파일.
// index.html 메인 스크립트는 { } 블록 안이라 바깥에서 st·act 를 못 본다 → 블록 끝의 한 줄
//   if (window.ZF) window.ZF.install((__code, __v) => eval(__code));
// 이 문으로 블록 안 이름을 읽고(X("st")) 감싼다(X("act = __v", 새함수)). 이 파일은 메인 스크립트보다 먼저 불러야 함.
(function () {
  "use strict";
  let X = null;   // 블록 안을 들여다보는 문 (install 때 받음)
  const ZF = window.ZF = {ready: false, version: 1};
  ZF.install = function (door) {
    X = door; ZF.X = door; ZF.ready = true;
    (ZF._boot || []).forEach(f => f());
  };
  ZF.onInstall = f => { if (ZF.ready) f(); else (ZF._boot = ZF._boot || []).push(f); };
})();
