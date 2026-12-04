import type { Rule } from "antd/es/form";

export const newPasswordRules: Rule[] = [
  { required: true, message: "请输入新密码" },
  {
    validator: async (_, value?: string) => {
      if (!value) return;
      if (Array.from(value).length < 12 || new TextEncoder().encode(value).length > 72) {
        throw new Error("至少输入 12 个字符，UTF-8 编码不超过 72 字节");
      }
      if (!/\p{Uppercase}/u.test(value) || !/\p{Lowercase}/u.test(value) || !/\p{Number}/u.test(value)) {
        throw new Error("需包含大写字母、小写字母和数字");
      }
    },
  },
];
