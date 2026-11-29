# PAK 解包工具（PUBG Mobile 系 UE4 mini pak / v14）

针对 `AOS_Beta4.7.0 … shell.signed.apk` 中 `lib/arm64-v8a/libUE4.so` 的 pak 加载逻辑编写的解包工具。
Python + Tkinter 图形界面，带命令行模式。

已用工作目录下的 5 个 pak 实测：

| 文件 | 条目数 | 索引 SHA1 | 结果 |
|---|---|---|---|
| `mini_obb.pak` | 108,936 | 通过 | 可列出/解包 |
| `mini_obb0_obb.pak` | 83 | 通过 | 83 个文件全部解出 |
| `mini_obbzsdic_obb.pak` | 60,683 | 通过 | 可列出/解包 |
| `res_cachesyspkgdiffmini_obb.pak` | 11,105 | 通过 | 可列出/解包 |
| `res_tempmini_obb.pak` | 3 | 通过 | 可列出/解包 |

## 安装

```bash
pip install -r requirements.txt
```

需要 Python 3.10+（Windows 自带 Tkinter）。

## 使用

图形界面：

```bash
python pak_unpacker.py
```

1. `打开 PAK…` 选择 `.pak` 文件；
2. 过滤框支持普通子串，也支持通配符 `*`、`?`（多个条件用空格或 `;` 分隔），例如 `*.json`、`Engine/Config/*.ini`、`*Grass*.uexp`；点击表头可按路径/大小/压缩/加密排序；
3. 点击每行左侧的 `☐` 勾选（或 Ctrl/Shift 多选），可用 `全选(当前过滤)`、`反选`、`清空`；`解包勾选/选中` 取勾选与列表选中的并集；
4. 默认输出目录为 **脚本所在目录下的 `Unpacked`**（可修改）；`跳过已存在`、`自动修正多块顺序` 可勾选；
5. 解包过程可 `停止`，失败条目写入输出目录下 `unpack_errors.log`。

命令行：

```bash
python pak_unpacker.py --cli mini_obb0_obb.pak Unpacked
python pak_unpacker.py --cli mini_obb.pak Unpacked --filter "Engine/Config/*.ini"
```

## 文件

- `paklib.py` —— 解析库（无 GUI 依赖）
- `pak_unpacker.py` —— Tkinter GUI + CLI
- `requirements.txt`

## 格式说明（已由样本验证）

1. 文件尾部 45 字节为 `FPakInfo`：
   `bEncryptedIndex(1) | Magic(4) | Version(4) | IndexHash[20] | IndexSize(8) | IndexOffset(8)`，
   本作 Magic = `0x506E0406`，Version = 14。
2. 用 ZUC（key=`01`×16，IV=`FF`×16）生成 16 个 32 位 key，依次异或还原
   `IndexOffset`、`IndexSize`、`bEncryptedIndex`、`IndexHash`。
3. 尾部倒数 841 字节处是 `PakEncryptionInfo`（256 字节 IndexKey、256 字节 IndexIV、256 字节
   IndexHash），用内置 RSA-2048 公钥（e=65537）解包，再按自定义 HashRSAKey 规则取出
   32 字节 AES key / IV。
4. 索引用 **AES-256-CBC** 解密（PKCS#7），解密后 SHA1 必须等于 footer 里的 `IndexHash`。
5. 索引结构：挂载点字符串 → 条目数 → 每条 `PakEntry`（Hash/Offset/Size/压缩方式/
   压缩块表/加密标志…）→ 文本段（目录/文件名 → 条目下标）。
6. 数据块加密（本作）：
   - `flag=16`：SP 混淆（4 字节 key `E5 5B 4E D1` + 32 位累加异或）；
   - `flag=53` 等：**魔改 SM4**（S 盒/FK/CK 均与标准 SM4 不同），key =
     `SHA1(小写文件名去扩展名 + 20 字节盐 + 十进制 flag)[:16]`；
   - 解出后按 zlib / zstd 解压。

> 注：`libUE4.so` 里这套实现与公开的 PUBG pak 工具同源，但本作更新了 magic、版本号、
> 块加密标志与盐表；工具中的盐表来自对样本的实测与公开实现对照。

## 已知限制

- 极少数条目（多为差分/补丁条目）的压缩块顺序不是自然顺序，也不一定是循环移位；
  `自动修正多块顺序` 只能处理“首块被移到后面”的循环移位（文本/JSON/常见资源魔数可识别）。
  若解出的个别文件内容错位，可关闭/开启该选项对比。
- 不支持 Oodle 压缩（本作样本均为 zstd/zlib）。
- 仅支持 Magic `0x506E0406`（PUBGM Global）与 Version 14 的 pak。

## 校验结果

- 5 个 pak 的索引 SHA1 全部匹配；
- `mini_obb0_obb.pak` 83 个条目全部解出，总计 9,290,617 字节；
- `mini_obb.pak` 随机抽取 200 个条目，解出长度与索引记录 100% 一致；
- `Engine/Config/BaseDeviceProfiles.ini`（4 个压缩块）解出 257,615 字节，内容完整。
