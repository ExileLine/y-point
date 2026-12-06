import { z } from "zod/v4";

// AG-UI 创建 Schema 前关闭动态代码生成，使协议校验兼容部署的 CSP。
z.config({ jitless: true });
