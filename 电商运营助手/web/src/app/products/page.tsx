import { redirect } from "next/navigation";
import { getWorkspaceView } from "@/lib/workspace-view";
import { getProductPage, getWorkspaceStores } from "@/lib/api";
import { ProductBrowser } from "@/components/product-browser";
import { LoadError } from "@/components/ops-ui";
export default async function ProductsPage({searchParams}:{searchParams:Promise<Record<string,string|undefined>>}) {
 const query=await searchParams; const view=await getWorkspaceView(); if(!view.user)redirect("/login");
 if(!view.workspace)return <main className="ops-page"><LoadError message={view.error ?? "暂无可用工作空间"}/></main>;
 const results=await Promise.allSettled([getProductPage(view.workspace.workspace.id),getWorkspaceStores(view.workspace.workspace.id)]);
 if(results[0].status==="rejected" || results[1].status==="rejected")return <main className="ops-page"><LoadError message="商品列表加载失败，请刷新重试；已有商品不会因此丢失。"/></main>;
 return <ProductBrowser key={view.workspace.workspace.id+":"+results[0].value.map(p=>p.id+":"+p.updated_at).join(",")} initialProducts={results[0].value} stores={results[1].value} canEdit={view.workspace.membership.role!=="viewer"} query={query}/>;
}
