# 手機透過 Cloudflare Access 使用 dashboard

從指定的 HTTPS 網域開啟網頁時，先由 Cloudflare Access 完成登入，FastAPI 再驗證登入憑證。手機瀏覽器透過同源請求讀取正式 MySQL 報表。設定與重新載入後，以手機實際登入驗收。

## 設定 Cloudflare

1. 準備固定的 Tunnel 公開網域，例如 `stocks.example.com`，將 Tunnel 服務指向本機 FastAPI。Cloudflare 與原站之間保留公開 Host 及 `Cf-Access-Jwt-Assertion` 標頭。
2. 在 Cloudflare Zero Trust 的 Access controls → Applications 建立 Self-hosted 應用程式。以該完整網域保護整站，包含 `/dashboard`、靜態資源和 `/api/*`。
3. 建立 Allow policy，只包含允許登入的 Email，選擇 Email 驗證碼或已設定的身分提供者。核對網域各路徑都套用到相同登入政策。
4. 記下 Team domain 和應用程式 Additional settings 的 Application Audience（AUD）。這些是驗證對象的識別資訊，與 Tunnel 憑證或 API Token 各自設定。[Cloudflare 應用程式設定](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/) · [AUD 與憑證驗證](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/)

## 設定 FastAPI

在本機 `.env` 或部署環境填入四項。網域和 Email 可用逗號分隔，Team domain 及網域只填主機名稱。允許 Email 必須和 Cloudflare 的 Allow policy 一致。

```dotenv
CAPITAL_CF_ACCESS_HOSTS=stocks.example.com
CAPITAL_CF_ACCESS_TEAM_DOMAIN=your-team.cloudflareaccess.com
CAPITAL_CF_ACCESS_AUD=replace-with-application-audience
CAPITAL_CF_ACCESS_ALLOWED_EMAILS=owner@example.com
```

安裝更新的依賴後，重新載入 FastAPI。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

尚未取得實際網域、Team domain、AUD 和允許 Email 時，保留範例欄位空白。這份程式的交付完成後，這些資訊仍須由部署端填入，並在 Cloudflare 建立對應應用。

## 實際驗證規則

- 直接由本機以 `localhost`、`127.0.0.1`、`[::1]` 存取時可使用 dashboard。連線須為 loopback，且沒有代理或 Access 標頭。
- 當任一 Access 設定填入時，外部 HTTP 和 WebSocket 連線都進行驗證，包含其他 API 與控制端點。填入部分設定時會拒絕外部存取，直到設定完整。
- 外部網域須符合 `CAPITAL_CF_ACCESS_HOSTS`，拒絕不同 Origin 和跨站請求。外部請求驗證 `Cf-Access-Jwt-Assertion` 的 RS256 簽章、Issuer、Audience、有效期、尚未生效時間（如有）及帳號。Email 必須在本機允許清單中。
- 公開金鑰從設定的 `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs` 取得，快取 5 分鐘。驗證失敗時回 401，網域或帳號不允許時回 403，設定或金鑰服務有問題時回 503。
- 設定檢查失敗時，錯誤訊息列出需要修正的環境變數名稱。HOSTS 填主機名稱，TEAM_DOMAIN 填完整 `*.cloudflareaccess.com`，AUD 複製應用程式識別碼，ALLOWED_EMAILS 填實際允許帳號。
- Token 由 Access 與瀏覽器工作階段處理。Dashboard 遇到原站回 401 時，顯示重新登入操作。若 Cloudflare 已將請求導向登入頁，重新整理網頁即可重新進入驗證流程。
- 對外的 `/api/v1` 籌碼與 P6 私有 API 仍須符合原本 Bearer Token 要求。當 Access 設定啟用，遠端呼叫也須先通過 Access。機器對機器整合需按其用途另外配置身分與政策。

## 驗收

1. 手機以指定公開網域開啟 `/dashboard`，看到 Access 登入流程。允許的 Email 登入後，可查籌碼、營收、季報及已連線的群益指數。
2. 無痕模式與未列入的 Email 應無法取得報表內容。用過期或其他 Access 應用的憑證，原站會拒絕。
3. 本機的 `http://127.0.0.1:8000/dashboard` 可直接操作，MySQL 的新報表期別能被讀取。
4. 檢查 API 與 Tunnel 的原站入口，確認所有外部入口都會經過這份 FastAPI 的驗證。

程式對照：[Access 驗證與中介層](../app/services/dashboard_access.py) · [Dashboard 報表](../app/api/dashboard_market_data.py) · [環境設定範例](../.env.example)
