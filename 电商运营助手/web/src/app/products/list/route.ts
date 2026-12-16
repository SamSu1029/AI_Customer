import { NextResponse } from "next/server";
import { getProductPage } from "@/lib/api";
import { getWorkspaceView } from "@/lib/workspace-view";
export async function GET(request:Request) {
 const view=await getWorkspaceView();if(!view.user)return NextResponse.json({message:"登录已过期，请重新登录。"},{status:401});
 if(!view.workspace)return NextResponse.json({message:"工作空间不可用。"},{status:403});
 const offset=Number(new URL(request.url).searchParams.get("offset") ?? 0);
 if(!Number.isSafeInteger(offset)||offset<0)return NextResponse.json({message:"分页参数无效。"},{status:400});
 try{return NextResponse.json(await getProductPage(view.workspace.workspace.id,offset));}catch{return NextResponse.json({message:"商品加载失败，请重试。"},{status:502});}
}
