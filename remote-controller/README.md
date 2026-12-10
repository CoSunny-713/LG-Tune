# 텔레비:ZONE 폰 리모컨

폰 리모컨 웹 → 중계 서버 → TV 웹 화면

## 실행
```bash
pnpm install
pnpm dev   # 리모컨 웹(:5174) + 로컬 중계 서버(:8787)
```
같은 와이파이의 폰에서 `http://노트북IP:5174` 를 연다.

## 배포
- 리모컨 웹: https://remote-controller-ff37.vercel.app/
- 중계 서버(AWS): `wss://d3gg6c84ek76tu.cloudfront.net/relay`
- Vercel 환경 변수 `VITE_RELAY_URL` 에 위 주소를 넣고 Redeploy

## 신호
- 접속: `{"type":"ui.ready","data":{"screen":"remote"}}`
- 버튼: `{"type":"remote.press","data":{"button":"up"}}`
