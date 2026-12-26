---
module: 监控查询
type: 运维说明
status: active
updated: 2026-12-26
---

# 仓库本机采样、标定与搬运复核

仓库电脑独立运行 [设备组件](../devices/warehouse/__main__.py)。主程序和业务插件只接收必要事件。原始图像、现场标定、允许核对的条码清单、模型权重、活动索引和本地事件库都留在仓库电脑。普通回放和用户主动发起的 AI 查货按[监控查询说明](warehouse_monitor.md)运行。

## 现场使用

1. 在本机打开离线 HTML 的“库区模型”，逐块核对巡拍中的蓝牌原图、相邻标牌和对应机位。图中顺序不表示距离。
2. 在“机位标定”查看新旧视野，选择或新建区域。点击“重新画”，沿地面依次选取顶点，再点“保存到预览”。下载文件后先运行校验。只在能辨认的堆货范围填写已核对网点。借用库位不需要登记或审批。
3. 照常先集中扫码，再分类打托。可用独立采样进程持续取图，另一个进程按游标同步。两者都需显式启动，不会因安装插件自行运行。不要等整车卸完才处理已有证据。
4. 在“搬运证据”按时间、机位、原始水印和框选位置核对。左右键切帧，检测框可以隐藏。用“手动框选一件货物”拖动或点击两个对角，得到本地命令可用的归一化坐标。
5. 有独立证据时逐件核对条码和托盘。后续移走、拆托或装车均应核对新画面。不能用同一时间扫码、颜色相似、叉车停留、车已离场或暂时没有活动来猜测单件去向。混货、错放和临时借位只列证据，由现场判断。

## 环境与文件

从博益仓库根运行 *python -m devices.warehouse*。独立分发设备端时保留完整的 *devices/warehouse/*、[共享包入口](../shared/__init__.py) 和[事件契约](../shared/warehouse_contract.py)，并维持原目录层级。Python 3.10 起可用。事件、签名、索引、校验和离线展示使用标准库。分析图像另需 OpenCV 和 NumPy，可在独立的 Python 3.10 环境使用 [CPU 依赖清单](../devices/warehouse/requirements.txt)。已有视觉虚拟环境可直接使用，避免替换线上或录像服务的依赖。

下文命令均使用虚构的本地文件名和演示时间。请在可信本机的独立私有目录运行，使用实际来源的时间、机位及文件。创建文件时禁止覆盖已有输出。查看单次分析后重复生成报告，应另取文件名。

~~~bash
umask 077
W="$HOME/warehouse-local"
mkdir -p "$W"
python -m devices.warehouse --help
python -m devices.warehouse init-site --output "$W/blank.json"
python -m devices.warehouse validate --site "$W/blank.json"
~~~

空白配置只声明七路机位。现场已经核对的配置直接用 *validate* 校验，不需要重新初始化。

### 从巡拍视频提取标牌

巡拍镜头在移动，只用于核对标牌相对位置。标注文件是 JSON 数组，每项包括已人工辨读的名称、分组、视频秒数、标牌中心、说明和需要对照的固定机位。下面是一个虚构条目。

~~~json
[
  {
    "name": "演示甲",
    "group": "长墙",
    "time_s": 12.4,
    "center": [0.41, 0.25],
    "note": "与下一块标牌之间有交界。",
    "cameras": [2, 6]
  }
]
~~~

~~~bash
python -m devices.warehouse survey --site "$W/blank.json" \
  --video "$W/walk.mp4" --annotations "$W/points.json" --output "$W/survey"
python -m devices.warehouse report --site "$W/blank.json" \
  --study "$W/survey/study.json" --output "$W/map.html"
~~~

程序按视频时间戳提取画面，在中心点检查是否有唯一的蓝色标牌连通区域，保留裁剪图和实际帧时间。未找到或无法唯一定位时换清晰画面复核。不推断文字，不把颜色检测当作网点识别。输出目录需为新目录。

[本地样本索引](../devices/warehouse/report.py)使用四个字段 *landmarks*、*cameras*、*cases*、*note*。每路静帧为包含 *camera*、*image* 和 *note* 的对象，可在 *historical* 提供同机位的历史画面与说明。每组搬运样本包含 *name*、*note* 和 *frames*。每帧提供 *camera*、*at*、*image*、*title*、*note*，可选原始水印 *osd* 和 *boxes*。图像使用索引所在目录内的相对路径，单张 JPEG 最大 1 MB。画面应保留未改动的原始依据。

### 标定与遮挡

[区域模型](../devices/warehouse/calibration.py)使用机位画面的相对坐标。左上角为 0、0，右下角为 1、1。货物底边中点作为接触地面的候选位置。每个区域有名称、用途、多边形和边界余量。三至六十四个不重复顶点按轮廓顺序填写，不能自交。余量为相对画面尺度，不代表米数。

| 用途 | 允许的解释 |
| --- | --- |
| *storage* | 堆货，只有核实过的范围才设置 *station* |
| *unload* | 取货或卸车方向 |
| *aisle* | 通道，经过不表示落货 |
| *loading* | 装车方向，进入范围不表示已经装车 |
| *blind* | 立柱、车体或其他遮挡，禁止推断目的网点 |

相邻候选同时返回。只在单侧边缘、另一侧尚未核准的情况下保留位置未知。盲区、与通道或装卸口重叠、候选超过八个时均不分配唯一网点。车辆位置变化、机位角度或可视范围改变时，重新核对并下载新版。改变标定会建立独立追踪断点，旧记录继续保留来源。

### 固定录像与断点续查

~~~bash
python -m devices.warehouse validate --site "$W/site.json"
python -m devices.warehouse analyze --database "$W/events.sqlite" --site "$W/site.json" \
  --video "$W/fixed.mp4" --camera 2 --start '2026-01-01T08:00:00+08:00' \
  --interval 0.5 --max-samples 60
python -m devices.warehouse report --database "$W/events.sqlite" --site "$W/site.json" \
  --output "$W/review.html"
~~~

再次使用相同来源和参数，去掉 *--max-samples* 即可续查。采用实际解码时间戳，按录像内容摘要、机位、起点、采样间隔、模型及标定区分断点。每帧处于同一笔本地事务内。中断后重读最后一帧校对时间，再继续处理。已完成的输入不会重复产生事件。

*--start* 要使用有来源、含时区的录像起点。若同时知道该段首帧的录像机水印，可提供 *--osd-start*，按同一段解码时间差分别保留两套时钟。仅对这段已知起点有效。不能把旧录像的差值带到新机位或新时段。真实快照按本机接收时间记账，没有独立水印数据时不补写。

默认只分析画面变化。单纯运动不会被识别成取托、落托、拆托或装车。若本机已安装可信的 YOLOE、PyTorch、CLIP 和 MobileCLIPTS，可显式向 *analyze* 或 *live* 添加以下选项。权重必须来自已验证的本地文件，不接受远程地址，不自动切换设备或下载模型。

~~~bash
--weights "$W/models/detector.pt" --text-weights "$W/models/encoder.ts" \
  --device cuda:0 --threshold 0.24 --labels-file "$W/allowed.txt"
~~~

可选 CPU 设备为 *cpu*。本地允许清单每行一个完整、准确的 6 至 32 位英数字条码。未指定清单时不自动绑定。检测器可产生货物、机械叉车和手动搬运车候选。按相邻帧的位置、大小与颜色分布做双向唯一匹配。初次取货、移动、停留后可能落托和再次移走均保留画面依据。默认停留观察窗为 4 秒，仅当移动过的货物在堆货范围持续可见时才形成候选。单看叉车停留无法确认落托。

首次落位记为 *drop*。从原落点重新起移时立即记录 *move*，直到在新位置再次满足停留与堆货区域条件，才记录二次落位候选 *relocate*。人工确认时也按此区分。连续丢失目标时保留最后可见帧，再用原轨迹编号写入 *last_seen*、关联状态 *unknown*、落区为空的中断记录。该记录时间是无法继续确认的时刻，不把旧落点延伸到该时刻，也不会让同机位其它目标一并失效。

只有精确命中允许清单、当帧唯一出现、并且完整条码区域被一个货物框唯一包含时，才为该件记录可见证据。不会将扫码顺序等同于托盘关系。相邻机位在 35 秒内仅按机位关系、类别和外观提出转场线索。遮挡、候选冲突、时间倒退和采样缺口会限制后续关联。跨机位不会自动继承条码或托盘。

### 复查二次移动与手动证据

同一固定机位、同一分辨率下，可用已人工选定的参考框复查箱组。程序以归一化相关值比较原位置和全图最佳位置，同时检查是否有第二处强匹配。默认最低相关值为 0.70，且第一和第二个独立峰值至少相差 0.10。这些是筛选参数，不代表准确率或身份概率。物品旋转、拆托、遮挡、光照变化和相似包装都可能令比对失效。

~~~bash
python -m devices.warehouse compare --reference "$W/ref.jpg" \
  --box 0.31 0.38 0.46 0.55 --images "$W/before.jpg" "$W/after.jpg" --output "$W/compare.json"
python -m devices.warehouse analyze --database "$W/events.sqlite" --site "$W/site.json" \
  --camera 2 --video "$W/fixed.mp4" --start '2026-01-01T08:00:00+08:00' \
  --template "$W/ref.jpg" --box 0.31 0.38 0.46 0.55
~~~

还可把人工确认过位置的静帧登记为待复核候选，时间来自报告和画面。*mark* 输出事件编号，先在离线报告中核对。*confirm* 要求明确传入 *--verified*，运行后从隐藏输入或标准输入读取完整条码，不把条码放进命令行或日志。

~~~bash
python -m devices.warehouse mark --database "$W/events.sqlite" --site "$W/site.json" \
  --camera 2 --image "$W/frame.jpg" --at '2026-01-01T08:01:10+08:00' \
  --osd '2026-01-01T08:01:04+08:00' --box 0.31 0.38 0.46 0.55 --kind drop
python -m devices.warehouse report --database "$W/events.sqlite" --site "$W/site.json" \
  --evidence "$EVENT" --output "$W/evidence.html"
python -m devices.warehouse confirm --database "$W/events.sqlite" \
  --event "$EVENT" --pallet-id demo-pallet --kind drop --verified
~~~

*EVENT* 为实际候选事件编号。*report --evidence* 同时接受本地事件编号、本地画面引用以及后台显示的相应摘要。按画面查询可能得到同帧多个目标。按事件查询还可列出该轨迹和已明确复核的同件同托记录。

只有单件证据时省略 *--pallet-id*。随托核对时使用本机维护的不透明托盘编号，同托有多件要对每件分别确认。对新的候选证据使用新的事件编号，按实际画面可标记 *pickup*、*move*、*drop*、*relocate*、*split*、*load* 或 *last_seen*。拆托和装车需要独立人工复核。新记录不覆盖旧记录，也不会给原托其他货物自动补写去向。已确认的同一条码和候选画面出现矛盾时会停止写入。

### 活动覆盖与实时运行

~~~bash
python -m devices.warehouse coverage --index "$W/index/warehouse.sqlite" \
  --since '2026-01-01T08:00:00+08:00' --until '2026-01-01T08:20:00+08:00' \
  --output "$W/coverage.json"
python -m devices.warehouse report --site "$W/site.json" --database "$W/events.sqlite" \
  --coverage "$W/coverage.json" --output "$W/coverage-report.html"
~~~

只读既有活动索引的 *periods* 表，单个查询窗最多一天。报告可额外接收不超过十二个查询结果构成的 JSON 数组。每路列出覆盖段、区域变化次数与超过六秒的采样缺口。若索引无记录则整段待核。抓图索引缺口和原录像是否存在须分别核实。

实时模式只加载可信本机项目已有的只读快照客户端和该项目的配置加载器。它不发起录像机回放，不连接付费服务，不更改既有服务。先核对机位、录像机负载和本机权限，避免重复启动。下例为显式单轮采样，不给正在运行的服务安装任务。

~~~bash
python -m devices.warehouse live --project "$HOME/warehouse-vision" \
  --database "$W/live.sqlite" --site "$W/site.json" --interval 2 --cycles 1
~~~

需要持续采样时省略 *--cycles*。每轮错开各路请求，最多三个只读快照同时在途，不叠加新一轮。目标采样间隔默认两秒，实际频率受设备、解码和推理耗时影响。失联、快照过慢、时间间隔超过六秒或大幅场景变化会结束受影响的轨迹。*gap* 代表整路采样中断，其 *track_id* 与 *event_id* 相同，关联为 *unknown*，无条码、托盘和网点。连续故障只记一次，恢复后重新建立轨迹。

设备仅初始化独立的本地 SQLite 事件库，权限为 0600，并校验库标识与版本。禁止指向原录像索引、共享业务数据库或已有未知文件。默认保留最近 1024 张证据缩略图，可用 *--keep* 调整。另保留每路参考图、断点所需的少量末帧及事件元数据。旧图淘汰后，事件仍可按机位和时间走原来的受控播放。原始录像保存期由录像机管理。本地数据库、预览、导出文件均可能含敏感信息，按现场数据保留要求单独管理。

### 导出和可选同步

~~~bash
python -m devices.warehouse export --database "$W/live.sqlite" --after 0 --limit 100 \
  --output "$W/events-01.json"
~~~

只导出 *schema_version* 和 *events*。按返回的 *next_cursor* 翻页，直到 *has_more* 为假。支持 *--since*、*--until* 和 *--filter-code*，后者使用隐藏输入。未配置任何网络凭据也可完成全部离线操作。

启用同步前，使用既有环境加载器向进程注入 *WAREHOUSE_VIDEO_TOKEN*，核对已授权的 HTTPS 控制台源站和时钟。程序不读取配置凭据文件，也不打印签名或密钥。使用专用的正式事件库，不要同步模拟数据、演示样本或过期记录。*SINCE* 使用带时区的实际起点，选择后台允许的最近 60 天。更换源站或起点会使用独立游标。

~~~bash
python -m devices.warehouse sync --database "$W/live.sqlite" --origin "$CONSOLE_ORIGIN" \
  --since "$SINCE" --follow --interval 8
~~~

只有显式运行 *sync* 才发送。省略 *--follow* 仅尝试一批。启用持续同步时默认八秒一次。无新事件时提交同样签名的空批次，让后台区分客户端失联与当前没有事件。心跳不代表七路均正常。接收端路径为 */warehouse-monitor/events/sync*，每批最多一百条且不超过 256 KiB。按共享契约对原始请求体和时间戳签名，不跟随重定向。只有 HTTP 200 且成功确认完整数量时才推进游标。超时或临时不可用最多退避重试三次。拒绝授权、合同错误、事件冲突或确认数量不符均需排查，不能修改旧事件冒充成功。

按 Ctrl+C 可分别停止采样和同步，保留最后成功断点。停用卸车业务插件不影响已有查单和普通监控入口。停止设备进程不会删除现有录像、事件或原服务，也不会变更主程序配置。

### 可选回放机位透传

有些旧版仓库端在 */open* 验签后跳转到 */play* 时会丢掉 *channel*。保留原程序时，请在播放器手动核对并切换机位。

如需启用[兼容入口](../devices/warehouse/playback.py)，维护时使用能同时导入 *warehouse_vision.video_service* 和 *devices.warehouse* 的同一可信环境，将原 ASGI 应用目标改为 *devices.warehouse.playback:create_app* 并启用 Uvicorn 的 *--factory*。保留原单进程、监听地址、受控端口和配置加载器。若原录像项目使用本地源码入口，可保留其项目根作为启动目录，用 *--app-dir* 指定博益组件所在的根目录。不要另起第二个播放器或新增转发端口。

原程序仍独立验签、发放会话及管理单路回放。包装器只对原应用已成功返回的 HTTP GET */open* 且状态为 303、唯一目标为本地 */play* 的响应传递单个合法机位编号 1 至 7。忽略重复、非法或不支持的参数。其它响应、会话、错误和重定向原样保留。通道使用编号而非菜单序号，通道集合发生变化时须重新核对。回退时恢复原 ASGI 应用目标和参数即可。

## 验证

~~~bash
python -m pytest -q tests/warehouse
ruff check devices/warehouse tests/warehouse
~~~

测试只用虚构标牌、合成录像、模拟快照、程序生成的二维码，以及不联网的签名请求与响应。未安装 OpenCV 时会跳过图像相关用例。验收现场另核对真实蓝牌、七路视野、时间差、遮挡、丢帧和带可读标签的连续搬运样本。采样缺失时应标明不能确认的范围，不能把模拟结果当作真实识别率。
