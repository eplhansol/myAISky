# myAISky MCP 준비 (2교시)

설정 파일: `.mcp.json` (이 폴더에서 `claude`를 켜면 읽힘. 처음 한 번 승인 창이 뜬다)

| MCP | 상태 | 필요한 것 |
|---|---|---|
| filesystem | 동작 확인 (도구 16개) | 없음. 이 폴더(`.`)만 접근 |
| sqlite | 동작 확인 (도구 6개) | 없음. `backend/weather_logs.db` |
| slack | 서버 기동 확인 (도구 8개) | 토큰 2개 (아래 2번) |
| github | 설정만 해 둠 | 토큰 1개 (아래 1번) |

토큰은 파일에 쓰지 않고 **Windows 사용자 환경변수**로 넣는다. `.mcp.json`은 `${이름}`으로 읽어 간다.
넣은 뒤에는 터미널과 Claude Code를 **새로 열어야** 반영된다.

## 1. GitHub
이미 `gh`로 로그인돼 있으면 PowerShell에서 한 줄:

```powershell
setx GITHUB_PAT (gh auth token)
```

## 2. Slack
- 회사 워크스페이스 말고 **실습용 워크스페이스**를 따로 만들어 쓸 것
- api.slack.com/apps → Create New App → From scratch
- OAuth & Permissions → Bot Token Scopes: `channels:read`, `channels:history`, `chat:write`, `users:read`, `reactions:write`
- Install to Workspace → `xoxb-…` 토큰 복사
- 팀 ID: 브라우저로 슬랙을 열었을 때 주소의 `T`로 시작하는 값

```powershell
setx SLACK_BOT_TOKEN "xoxb-..."
setx SLACK_TEAM_ID "T..."
```

봇이 메시지를 올릴 채널에서 `/invite @앱이름` 으로 봇을 초대해야 한다.

## 3. 기상청 API (MCP 아님, 백엔드가 쓰는 키)
- data.go.kr 가입 → "기상청_단기예보 조회서비스" 활용신청 → 마이페이지에서 일반 인증키 복사
- `.env.example`을 `.env`로 복사해 `KMA_SERVICE_KEY=` 뒤에 붙여 넣기 (`.env`는 커밋 제외)

## 확인
```powershell
cd C:\myAISky
claude mcp list
```
네 개 모두 `Connected`가 나오면 끝. `Pending approval`이면 `claude`를 켜서 승인.
