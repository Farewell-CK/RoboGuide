# NAVI HTTPS 公网入口

本目录记录 2026-12-04 完成的公网接入及数据库代理连接容错调整，可与 `naviindoor` 原生 Android 模块配合使用。手机端在连接设置中保存公网地址即可使用现有 APK。

## 架构

手机通过 HTTPS 访问云服务器上的 Nginx。Nginx 经已授权的 SSH 反向转发连接 GPU 本机的受保护网关（127.0.0.1:19000）。视觉请求转到 DINOv2/Swin-L，数据请求转到本机数据库代理（127.0.0.1:18001），代理访问 Supabase Auth、REST 与 Storage。

网关使用随机生成的 256 位访问凭据和限定的业务接口范围。实际凭据、项目密钥、服务器账号及隧道私钥由部署者在私有配置中维护。

## 文件

- `gateway.cjs`：GPU 本机网关，校验访问凭据，限制接口、请求大小及并发。
- `database-relay.cjs`：Supabase 数据库代理，优先通过直接 TLS 连接，建立连接失败时尝试既有本机 HTTP CONNECT 代理（127.0.0.1:17997）；未发送 HTTP 请求时才切换连接，避免因重试而重复提交业务写入。
- `auth-trace.cjs`：记录认证请求状态、错误类型及耗时。
- `ensure-cloud-entry.sh`：启动和检查网关及已有的受限 SSH 隧道。
- `cloud-enable-domain.sh`：在云端配置 Nginx、Let's Encrypt HTTPS 及自动续期。
- `test-gateway.cjs`：使用本机模拟后端检查转发和接口限制。

## 部署流程

1. 准备已获准上线的域名和云服务器，设置 DNS A 记录指向其公网 IPv4。安全组开放 HTTP 80 和 HTTPS 443；视觉与数据库后端只需监听本机接口。
2. 将本目录复制至 GPU 服务目录。依照现有视觉服务部署说明启动 DINOv2/Swin-L。使用实际 Supabase 项目引用作为 `NAVI_SUPABASE_PROJECT` 环境变量，执行 `node database-relay.cjs`，并由既有进程守护机制管理。需要备用通道时复用已授权的本机 17997 出口代理。
3. 在 GPU 目录下建立权限受限的 `private/gateway.json`，其中 `token` 是随机 32 字节十六进制字符串，`vision` 和 `database` 分别是后端基地址，例如 `http://127.0.0.1:8002` 和 `http://127.0.0.1:18001`。使用 `node gateway.cjs private/gateway.json` 验证本机网关。
4. 使用已授权的专用 SSH 转发账号。云端转发仅监听 `127.0.0.1:19010`，目标为 GPU 上的 `127.0.0.1:19000`。将云端实际公网地址及 SSH 端口保存在 `private/tunnel.json`，专用私钥保存在 `private/tunnel_ed25519`，通过可信管理渠道核对子服务器主机公钥后保存 `private/cloud-known-hosts`。执行 `bash ensure-cloud-entry.sh`，并配置既有守护任务定期检查。
5. 在云服务器完成基础 Nginx、Python 3、curl 环境安装后，管理员执行 `sudo bash cloud-enable-domain.sh api.example.cn`（将示例域名替换为自己的已备案域名，可附加证书联系人邮箱参数）。脚本检查内部隧道、备份已有 Nginx 配置，签发免费证书，配置 443 转发并启动自动续期。最终检查证书续期模拟结果和 `NAVI_DOMAIN_HTTPS_READY`。
6. 在 App 连接设置填写 `https://<域名>/access/<私有访问凭据>/vision`、`https://<域名>/access/<私有访问凭据>/database` 和现有 Supabase 客户端公开密钥。通过 HTTPS 验证健康检查、登录、地图、参考图、定位、导航及避障功能。

## 验证记录

2026-12-04，北京 ECS 公网证书签发并通过 TLS 校验。GPU 至 ECS 隧道可达。发现 GPU 出口代理建立连接间歇超时，导致手机数据库连接返回 502；连接容错修改经临时服务四次并发健康检查均返回 200，替换后公网数据库健康接口连续四次返回 200（约 0.3～1.1 秒），视觉健康接口返回 200。用户已完成手机公网登录。完整路线和避障实地验收还需要现场测试。

本目录是已部署脚本的可移植源码。项目引用、域名以及部署目录改为运行时配置，以便在不同服务器复用。生产连接配置由管理员私下分发。

## 本地检查

```bash
node --check database-relay.cjs
node --check auth-trace.cjs
node test-gateway.cjs
bash -n cloud-enable-domain.sh
bash -n ensure-cloud-entry.sh
```
