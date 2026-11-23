# 脚本入口

所有命令从项目根目录运行，详细参数见`--help`和documents/运行手册.md。

主线为：model_download → evaluate_qwen14 → smoke_qwen14 → train_qwen14 → evaluate_qwen14_adapter → score。当前权重已训练好，无需为了使用项目重新训练。

predict.py提供单条CLI推理；它不执行订单或资金动作。smoke_training_check.py与src中的训练入口保留4B历史实验用途，不能给4B加载14B adapter。

configs/experiment.json用于记录实际参数，当前入口参数仍在脚本中；不得只编辑该JSON就声称训练配置已变化。
