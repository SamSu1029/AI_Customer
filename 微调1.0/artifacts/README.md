# 模型产物

本地完整交付包包含`qwen3_14b_adapter/`，来自`qwen14_pilot_20261123_113039/best`，最佳checkpoint为50。

这是LoRA adapter，不是完整14B基础模型。需要配合Qwen/Qwen3-14B，revision `40c069824f4251a91eefaf281ebe4c544efd3e18`。adapter_model.safetensors约80MiB；配套tokenizer、配置及README均保留。

Git忽略本目录的权重文件。Git用户需从本项目交付包取得adapter，或按相同数据和环境重新训练；不提供虚构的公网权重下载地址。基础模型由scripts/model_download下载并核对冻结文件哈希，不打入源码包。

adapter与配套文件的SHA256见reports/source_manifest.json。模型声明及基础模型许可证请保留，项目自有代码的公开再许可范围未另行授权，不擅自增加开源许可证。
