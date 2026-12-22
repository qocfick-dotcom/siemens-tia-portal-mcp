# TIA Portal V20 梯形图

## 手写一个 FC

把下面的图稿保存为 UTF-8 文件 `Demo.lad`。首行依次为 FC 名、固定编号和块注释。可用 `title` 单独指定块标题。每个 `>` 开始一个网络，`//` 后的内容写入中文网络注释。

```text
Demo 500 请求示例
% Bool permit
@ T=Delay
> 许可
// 自动模式或无故障的手动模式
Ready ( Auto | Manual /Fault ) : =#permit
#permit : TON,T,T#5s
> 请求
#permit Delay.Q Step=1 : +Request Step<2
```

示例只演示接线。项目中需要存在对应的全局符号和计时器实例。图稿由人逐网络编写，工具不转换 SCL。写入前要自行确认动作顺序和互锁。

| 图稿 | 含义 |
| --- | --- |
| `% Bool permit`、`#permit` | 定义 TEMP，引用局部变量 |
| `@ T=Delay` | 给符号定义简写，`T#5s` 等类型常量保持原样 |
| `A B`、`A ( B \| /C )` | 串联、并联、常闭触点 |
| `Step=1`、`d%Count>=5` | 默认按 Int 比较，显式类型前缀可指定 DInt |
| `: =Q`、`A : +Q -R` | 冒号左侧为条件，留空时直接接电源。右侧依次为普通线圈、置位和复位示例 |
| `Dest<1`、`$Dest<Source` | MOVE、S_MOVE |
| `ADD,i,A,B,C`、`SUB,d,A,B,C` | 算术运算，最后一项为目标 |
| `TON,Delay,T#5s` | TON，Q 和 ET 引脚留空，可在后续网络读实例成员 |
| `LEN,Code,#n`、`CHARS,Buffer[0],#n,Code` | LEN、Chars_TO_Strg，起始偏移为 0 |
| `!Update`、`~Done`、单独一行 `[Done]` | 无参数 FC 调用、跳转和目标标签。跳转放在网络末尾 |

类型缩写为 `i` Int、`u` UInt、`d` DInt、`ud` UDInt、`a` USInt、`s` SInt、`r` Real 和 `l` LReal。符号名中不使用空格。支持结构成员、单维下标、位切片、输入字节和全局常量。

## 本地工具

所有文件参数都用绝对路径，单文件上限 16 MiB。五个本地工具不要求博途连接。先用 `superplc_lad_write` 预览，目标文件夹应已存在。

```json
{
  "source_path": "D:\\Demo\\Demo.lad",
  "output_path": "D:\\Demo\\VCI\\PLC\\Blocks\\Demo.xml",
  "dry_run": true
}
```

确认预览后使用同一组参数，将 `dry_run` 设为 `false`。可用 `expected_digest` 绑定预览的 `digest`。写入后工具会回读本地文件。

| 工具 | 输入与结果 |
| --- | --- |
| `superplc_lad_write` | `drawing` 或 `source_path` 二选一。生成新 FC 的 V20 SimaticML XML，拒绝覆盖 |
| `superplc_lad_validate` | `source_path` 指向 XML。检查对象、UId、引脚、接线、局部变量和跳转标签。返回块、网络和动作数量 |
| `superplc_lad_read` | XML 的 `network_index` 从 1 开始，`limit` 默认 5，最多 50。返回标题、注释、条件和动作，用 `next_index` 翻页 |
| `superplc_lad_patch` | 指定 XML、输出路径、网络序号和 `operation`。用 `insert` 在目标前插入，末尾追加用网络数加一。用 `replace` 替换，`delete` 删除。插入和替换的 `drawing` 只写一个完整网络，含标题、注释和接线。原位更新要求传回预览中的 `source_digest` |
| `superplc_lad_compare` | `source_path` 和 `compare_with` 均为 XML。返回块头差异、变化的网络编号和字段。最多列出前 100 个变化网络 |

读图、编辑和比较支持本页所列指令的纯 LAD FC/FB 子集。比较会忽略博途重排的 ID、部分自动补齐的指令版本与数字字面量类型，核对接口、条件、动作顺序、操作数、标签和多语言标题与注释。结果只代表解码范围内一致，不能证明运行时等价。遇到不支持的指令或无法解析的接线会报错。

将合法取得的 V20 PublicAPI Schemas 目录放到 `schema/PublicAPI/V20/Schemas/`。本地写入、编辑和校验会检查 FlgNet 与接口片段。缺少 XSD 时返回 `xsd=unavailable`，传 `require_xsd=true` 可要求必须通过。XSD 不能替代博途编译。

## 新块导入

`superplc_import_blocks` 和 `superplc_change_transaction` 的 `create_blocks=true` 走同一条路径。只用于明确授权的离线工程新增块。需要已绑定的 V20 PLC、已有 VCI 工作区及匹配的本地根目录。先核实目标，再用以下参数预览。

```json
{
  "workspace_name": "DemoVCI",
  "local_path": "D:\\Demo\\VCI",
  "relative_paths": ["\\PLC\\Blocks\\Demo.xml"],
  "dry_run": true
}
```

- 首级目录为 `PLC` 或实际 PLC 名，第二级为 `程序块`、`Program blocks` 或 `Blocks`。后续目录对应程序组。文件名必须与块名完全一致，每个 XML 限一个固定编号、无命名空间的 LAD FC 或 FB。
- 预检要求 XSD 可用。拒绝重复名称、同类型同编号、已有映射、越界路径、混合更新、强制覆盖及自动扩大范围。
- 传 `dry_run=false` 执行。复用预览时带回 `expected_digest`，也可在共享会话中附加 `expected_target`。块导入在同一事务内执行，不使用覆盖选项。失败时以实际返回的事务状态为准。
- 事务提交后编译并导出逐块比较。全部一致才建立映射。仅对本次新增、内容已核对且初始状态为 Unknown 的映射初始化状态。保存后逐路径检查 VCI 是否相等。成功返回 `applied` 和 `post_compare.verified=true`。
- `rolled_back` 表示本批导入已回滚。`applied_compile_failed` 表示导入已提交但编译失败，未保存。`applied_save_failed` 或 `changed_unverified` 需要检查返回的阶段、映射和工程状态，按原事件核对，避免重复提交。编译、回读、映射及保存位于导入事务之后，后续失败时工程可能已改变。
- 本流程不下载、不切换工程、不操作运行值。已有映射的修改继续使用普通 `superplc_change_transaction`。

运行离线测试可用 `python -m unittest discover -s tests -p test_lad.py`。测试使用合成图稿和模拟导入接口，不依赖工程或设备。
