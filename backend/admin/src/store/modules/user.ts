import { defineStore } from "pinia";
import {
  type userType,
  store,
  router,
  resetRouter,
  routerArrays,
  storageLocal
} from "../utils";
import {
  type UserResult,
  type RefreshTokenResult,
  getLogin,
  logoutApi,
  refreshTokenApi
} from "@/api/user";
import { useMultiTagsStoreHook } from "./multiTags";
import {
  type DataInfo,
  getToken,
  setToken,
  removeToken,
  userKey
} from "@/utils/auth";

export const useUserStore = defineStore("pure-user", {
  state: (): userType => ({
    // 头像
    avatar: storageLocal().getItem<DataInfo<number>>(userKey)?.avatar ?? "",
    // 用户名
    username: storageLocal().getItem<DataInfo<number>>(userKey)?.username ?? "",
    // 昵称
    nickname: storageLocal().getItem<DataInfo<number>>(userKey)?.nickname ?? "",
    // 页面级别权限
    roles: storageLocal().getItem<DataInfo<number>>(userKey)?.roles ?? [],
    // 按钮级别权限
    permissions:
      storageLocal().getItem<DataInfo<number>>(userKey)?.permissions ?? [],
    // 前端生成的验证码（按实际需求替换）
    verifyCode: "",
    // 判断登录页面显示哪个组件（0：登录（默认）、1：手机登录、2：二维码登录、3：注册、4：忘记密码）
    currentPage: 0,
    // 是否勾选了登录页的免登录
    isRemembered: false,
    // 登录页的免登录存储几天，默认7天
    loginDay: 7
  }),
  actions: {
    /** 存储头像 */
    SET_AVATAR(avatar: string) {
      this.avatar = avatar;
    },
    /** 存储用户名 */
    SET_USERNAME(username: string) {
      this.username = username;
    },
    /** 存储昵称 */
    SET_NICKNAME(nickname: string) {
      this.nickname = nickname;
    },
    /** 存储角色 */
    SET_ROLES(roles: Array<string>) {
      this.roles = roles;
    },
    /** 存储按钮级别权限 */
    SET_PERMS(permissions: Array<string>) {
      this.permissions = permissions;
    },
    /** 存储前端生成的验证码 */
    SET_VERIFYCODE(verifyCode: string) {
      this.verifyCode = verifyCode;
    },
    /** 存储登录页面显示哪个组件 */
    SET_CURRENTPAGE(value: number) {
      this.currentPage = value;
    },
    /** 存储是否勾选了登录页的免登录 */
    SET_ISREMEMBERED(bool: boolean) {
      this.isRemembered = bool;
    },
    /** 设置登录页的免登录存储几天 */
    SET_LOGINDAY(value: number) {
      this.loginDay = Number(value);
    },
    /** 登入 */
    async loginByUsername(data) {
      return new Promise<UserResult>((resolve, reject) => {
        getLogin(data)
          .then(data => {
            if (data.code === 0) {
              setToken(data.data);
              resolve(data);
            } else {
              reject(data.message);
            }
          })
          .catch(error => {
            reject(error);
          });
      });
    },
    /**
     * 通知后端吊销当前浏览器持有的令牌（尽力而为，不等待结果）
     *
     * 必须在 `removeToken()` / `storageLocal().clear()` **之前**调用：
     * 内部依赖 `getToken()` 读取令牌，本地清理之后就什么都拿不到了。
     *
     * 不 await 是刻意的：登出/强制下线必须立刻完成，断网或令牌已过期
     * 都不该把用户卡在页面上。失败也只是「服务端那枚令牌留到 exp 自然失效」，
     * 与不调用时的行为一致，不会更差。
     */
    revokeCurrentTokens() {
      // getToken() 内部是 JSON.parse(cookie)，cookie 若是非 JSON 的旧格式就会抛异常。
      // 不包住的话异常会让 logOut() 在第一句就中断 —— 既不发请求，也不清本地、
      // 也不跳登录页，表现为「点退出没反应」。这里降级为跳过吊销。
      let token: DataInfo<number> | undefined;
      try {
        token = getToken();
      } catch (err) {
        console.warn("[logout] 读取本地令牌失败，跳过服务端吊销：", err);
        return;
      }
      const { accessToken, refreshToken } = token ?? {};
      if (!accessToken && !refreshToken) {
        // 两种来源都没有令牌：通常是已过期被浏览器删掉，或刚点过「清空缓存」。
        // 此时无令牌可吊销，属预期情况，但打一条日志便于排查「后端为什么没收到」。
        console.warn(
          "[logout] 本地无可用令牌（cookie 与 user-info 均为空），跳过 /api/auth/logout"
        );
        return;
      }
      logoutApi({ accessToken, refreshToken }).catch(err => {
        // 仍然不阻塞登出，但不再完全静默：后端没起、代理不通、404 都从这里看得见。
        console.warn(
          "[logout] 通知后端吊销失败（本地清理照常进行）：",
          err?.message ?? err
        );
      });
    },
    /** 登出（先通知后端吊销令牌，再清理本地状态） */
    logOut() {
      this.revokeCurrentTokens();
      this.username = "";
      this.roles = [];
      this.permissions = [];
      removeToken();
      useMultiTagsStoreHook().handleTags("equal", [...routerArrays]);
      resetRouter();
      router.push("/login");
    },
    /** 刷新`token` */
    async handRefreshToken(data) {
      return new Promise<RefreshTokenResult>((resolve, reject) => {
        refreshTokenApi(data)
          .then(data => {
            if (data.code === 0) {
              setToken(data.data);
              resolve(data);
            } else {
              reject(data.message);
            }
          })
          .catch(error => {
            reject(error);
          });
      });
    }
  }
});

export function useUserStoreHook() {
  return useUserStore(store);
}
