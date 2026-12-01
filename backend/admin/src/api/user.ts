import { http } from "@/utils/http";

export type UserResult = {
  code: number;
  message: string;
  data: {
    avatar: string;
    username: string;
    nickname: string;
    roles: Array<string>;
    permissions: Array<string>;
    accessToken: string;
    refreshToken: string;
    expires: string;
  };
};

export type UserInfo = {
  avatar: string;
  username: string;
  nickname: string;
  email: string;
  phone: string;
  description: string;
};

export type UserInfoResult = {
  code: number;
  message: string;
  data: UserInfo;
};

/** 刷新令牌的返回值与登录一致（store 里的 handRefreshToken 会直接 setToken） */
export type RefreshTokenResult = UserResult;

/** 图形验证码（服务端生成，答案只存在 Redis 里） */
export type CaptchaResult = {
  code: number;
  message: string;
  data: {
    captchaId: string;
    /** data:image/png;base64,... 可直接作为 img 的 src */
    image: string;
    /** 剩余有效期（秒） */
    expiresIn: number;
  };
};

/** 登录入参：验证码与「记住我」都由服务端校验/下发 */
export type LoginParams = {
  username: string;
  password: string;
  captchaId?: string;
  captchaCode?: string;
  rememberMe?: boolean;
  rememberDays?: number;
};

/** 获取图形验证码 */
export const getCaptcha = () => {
  return http.request<CaptchaResult>("get", "/api/auth/captcha");
};

/** 登录 */
export const getLogin = (data?: LoginParams) => {
  return http.request<UserResult>("post", "/api/auth/login", { data });
};

/** 获取当前用户信息 */
export const getMine = () => {
  return http.request<UserInfoResult>("get", "/api/auth/me");
};

/** 更新当前用户信息 */
export const updateMine = (data: {
  nickname?: string;
  email?: string;
  bio?: string;
  avatar?: string;
}) => {
  return http.request<{ code: number; message: string }>(
    "put",
    "/api/auth/me",
    {
      data
    }
  );
};

/** 刷新token（后端暂未实现，占位） */
export const refreshTokenApi = (data?: object) => {
  return http.request<UserResult>("post", "/api/auth/refresh-token", { data });
};

/**
 * 登出：把令牌交给后端记入吊销名单
 *
 * accessToken / refreshToken 都放在 body 里，而不是走 Authorization 头。
 * 原因在拦截器：accessToken 过期时它会先去刷新，刷新失败又回调 logOut，
 * 而 logOut 又会调本接口 —— 死循环。所以本接口在 src/utils/http/index.ts
 * 的请求白名单里，不参与自动附加与刷新。
 */
export const logoutApi = (data?: {
  accessToken?: string;
  refreshToken?: string;
}) => {
  return http.request<{
    code: number;
    message: string;
    data?: { revoked: number };
  }>("post", "/api/auth/logout", { data });
};

/** 个人安全日志（后端暂未实现，占位） */
export const getMineLogs = (data?: object) => {
  return http.request<{
    code: number;
    message: string;
    data?: { list: Array<any>; total?: number };
  }>("get", "/api/auth/me-logs", { data });
};
