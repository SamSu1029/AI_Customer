import Link from "next/link";
import { redirect } from "next/navigation";
import { Store,ArrowRight } from "lucide-react";
import { getWorkspaceView } from "@/lib/workspace-view";
import { getWorkspaceStores } from "@/lib/api";
import { PageHeading,EmptyState,LoadError,StatusBadge,platformNames } from "@/components/ops-ui";
import { OpsDrawer } from "@/components/ops-drawer";
import { StoreCreateForm } from "@/components/store-create-form";
export default async function StoresPage(){const view=await getWorkspaceView();if(!view.user)redirect("/login");if(!view.workspace)return <main className="ops-page"><LoadError message={view.error??"暂无可用工作空间"}/></main>;
 let stores;try{stores=await getWorkspaceStores(view.workspace.workspace.id);}catch{return <main className="ops-page"><LoadError message="店铺加载失败，请重试。"/></main>;}
 return <main className="ops-page"><PageHeading eyebrow="STORES & INVENTORY" title="店铺与库存" description="按店铺管理商品归属，及时查看库存和出入库记录。">{view.workspace.membership.role!=="viewer"&&<OpsDrawer title="创建店铺" label="新建店铺"><StoreCreateForm/></OpsDrawer>}</PageHeading>{stores.length===0?<section className="ops-panel"><EmptyState title="还没有店铺" description="先创建一个店铺，为商品和库存建立归属。"/></section>:<div className="store-grid">{stores.map(s=><section key={s.id} className="ops-panel store-card"><div className="flex items-center justify-between"><span className="metric-icon"><Store size={21}/></span><StatusBadge status={s.status}/></div><h2>{s.name}</h2><p>{platformNames[s.platform]} · 负责人 {s.owner_name??"未设置"}</p><div className="store-card-footer"><Link href={"/products?store="+s.id} className="text-link">查看商品</Link><Link href={"/stores/"+s.id} className="ops-button secondary">库存与详情 <ArrowRight size={14}/></Link></div></section>)}</div>}</main>;
}
