package com.jieban.family;

/**
 * 编译期预置。
 *
 * 家属装完 App 不该再被要求手打服务器地址——那是部署信息，不是家属该记住的东西。
 * 这里给一个默认值：机构部署在公网的那台。LAN 部署、或者换了机器，
 * 扫一次邀请二维码就会覆盖它（见 MainActivity.takeLink），不需要重装。
 *
 * 换部署地址只改这一行，然后 ./build.sh 重新打包。
 */
public final class Config {
    public static final String DEFAULT_SERVER = "https://jieban.saidao.asia";

    private Config() {
    }
}
