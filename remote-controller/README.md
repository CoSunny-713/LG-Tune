# 테레비:ZONE 폰 리모컨

폰 리모컨 웹 → 중계 서버 → TV 웹 화면

> 팀원 저장소 [lgax-team2/remote-controller](https://github.com/lgax-team2/remote-controller) main `6d91906` 을 복사해 온 것 (12/10). 여기서 '눌러서 말하기 → TV 대답' 을 붙임. 원본 저장소는 건드리지 않음.
> 저장소 맨 위 폴더에서: 처음 한 번 `pnpm remote:setup` → `pnpm relay`(중계 8787) · `pnpm remote`(리모컨 5174). TV 확인 화면은 `pnpm dev:be` 뒤 `http://localhost:8000/api/zones/demo1/voice/tv?relay=ws://localhost:8787`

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
- **말하기 되는 리모컨(12/10)**: 맨 위에서 `pnpm remote:pages` → `frontend/preview/phone/` 에 빌드(.env.pages = 우리 백엔드 중계 `wss://d3gg6c84ek76tu.cloudfront.net/api/zones/relay`). release 로 올리면 `https://lg-telev-zone.vercel.app/preview/phone/index.html?room=demo`. TV 화면과 같은 `?room=` 으로 열어야 이어짐

## 신호
- 접속: `{"type":"ui.ready","data":{"screen":"remote"}}`
- 버튼: `{"type":"remote.press","data":{"button":"up"}}` (리모컨 → TV)
- 말: `{"type":"voice.text","data":{"text":"소리 키워줘","alts":["소리 키워 줘"]}}` (리모컨 → TV). 눌러서 말하기를 누른 채 말하고 떼면 브라우저 받아쓰기(ko-KR) 결과를 보냄
- 대답: `{"type":"voice.reply","data":{"heard":"소리 키워줘","status":"do","say":"소리를 2칸 키웠어요."}}` (TV → 리모컨). TV 가 음성 API 에 묻고 실행한 뒤 대답을 소리로 읽고, 리모컨 화면에도 글자로 보여 줌

마이크(받아쓰기)는 https 주소나 localhost 에서만 켜진다. 폰에서 `http://노트북IP:5174` 로 열면 마이크가 안 켜져서 말하기 버튼에 그 안내가 나옴.

폰에서 진짜로 말하려면 https 주소가 필요 → cloudflared 터널 (무료, 가입 없음):
```
winget install Cloudflare.cloudflared      # 처음 한 번 (Windows)
cloudflared tunnel --url http://localhost:5174
```
나오는 `https://….trycloudflare.com` 을 폰에서 열면 마이크가 켜지고, 중계는 같은 주소의 `/ws` 로 붙는다(vite 가 8787 로 넘김).
