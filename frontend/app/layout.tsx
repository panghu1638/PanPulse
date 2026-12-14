import type { Metadata } from "next";
import ClientErrorBeacon from "@/components/ClientErrorBeacon";
import DemoModeBanner from "@/components/DemoModeBanner";
import IntradayBroadcastDock from "@/components/IntradayBroadcastDock";
import "./globals.css";

const IS_DEMO_MODE = process.env.NEXT_PUBLIC_DEMO_MODE === "1";

export const metadata: Metadata = {
  title: "复盘工作台 · A股盘面与交易复盘",
  description: "A股情绪主线、资金观察、个股复盘与账户风控工作台",
};

// 最早期的错误信标（内联脚本，不依赖 React 挂载）：JS 报错 / Promise 拒绝 /
// 代码或样式文件加载失败都会报回 /api/client-errors，远程设备排障不再两眼一抹黑。
const BEACON_SCRIPT = `(function(){
  var n=0,s={};
  function r(kind,msg,src){
    if(n>=12)return;var k=kind+"|"+msg+"|"+src;if(s[k])return;s[k]=1;n++;
    try{
      var q=new URLSearchParams({kind:kind,msg:String(msg).slice(0,400),src:String(src||"").slice(0,200),ua:navigator.userAgent.slice(0,160),href:location.href.slice(0,160)});
      fetch("/api/client-errors?"+q.toString(),{mode:"no-cors"}).catch(function(){});
    }catch(e){}
  }
  window.addEventListener("error",function(e){
    var t=e.target&&e.target.tagName;
    if(t==="SCRIPT"||t==="LINK"||t==="IMG"){r("resource",t+" 加载失败",(e.target&&e.target.src)||e.target.href||"");}
    else{r("js",e.message,(e.filename||"")+":"+(e.lineno||0));}
  },true);
  window.addEventListener("unhandledrejection",function(e){r("promise",(e.reason&&e.reason.message)||e.reason||"");});
  setTimeout(function(){r("alive","内联脚本已执行");},2500);
})();`;

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="zh-CN">
      <body>
        {!IS_DEMO_MODE && <script dangerouslySetInnerHTML={{ __html: BEACON_SCRIPT }} />}
        <DemoModeBanner />
        {children}
        {/* 构建版本角标（2026-10-15 联审）：右下角一眼验收「前端更新生效没」，
            免去开 DevTools / grep bundle；构建 ID 同 SHA（见 next.config.mjs），
            角标新 SHA 就必然是新包 */}
        <div
          className="service-version-badge"
          title={`前端构建版本 ${process.env.NEXT_PUBLIC_GIT_SHA ?? ""}（后端另见 /api/health）`}
        >
          v{process.env.NEXT_PUBLIC_GIT_SHA ?? "dev"}
        </div>
        {!IS_DEMO_MODE && <IntradayBroadcastDock />}
        <ClientErrorBeacon />
      </body>
    </html>
  );
}
