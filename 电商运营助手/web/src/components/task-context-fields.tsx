"use client";

import { useState } from "react";
import type { Product, Store } from "@/types";

export function TaskContextFields({ products, stores, disabled, requiredContext = ["product_id", "store_id"] }: {
  products: Product[]; stores: Store[]; disabled: boolean; requiredContext?: string[];
}) {
  const [productId, setProductId] = useState("");
  const [storeId, setStoreId] = useState("");
  const product = products.find(item => String(item.id) === productId);
  const productOnly = requiredContext.length === 1 && requiredContext[0] === "product_id";
  const storeOnly = requiredContext.length === 1 && requiredContext[0] === "store_id";
  const either = requiredContext.includes("product_id") && requiredContext.includes("store_id");
  const availableStores = product ? stores.filter(item => item.id === product.store_id) : stores;

  return <div className="grid gap-3">
    <p className="row-detail">{productOnly ? "此任务需要关联一个商品。" : storeOnly ? "此任务需要关联一个店铺。" : "请至少关联一个商品或店铺。"}</p>
    <div className={"grid gap-3" + (storeOnly ? "" : " sm:grid-cols-2")}>
      {!storeOnly && <label className="editor-field">关联商品
        <select name="product_id" className="ops-input" disabled={disabled} value={productId}
          required={productOnly || (either && !storeId)}
          onChange={event => {
            const value = event.target.value;
            setProductId(value);
            const selected = products.find(item => String(item.id) === value);
            setStoreId(selected?.store_id ? String(selected.store_id) : "");
          }}>
          <option value="">选择商品（最近20条）</option>
          {products.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </label>}
      <label className="editor-field">关联店铺
        <select name="store_id" className="ops-input" disabled={disabled} value={storeId}
          required={storeOnly || (either && !productId)} onChange={event => setStoreId(event.target.value)}>
          <option value="">{product && !product.store_id ? "该商品尚未绑定店铺" : "选择店铺"}</option>
          {availableStores.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </label>
    </div>
  </div>;
}
