// Build with the existing Windows framework compiler. No registration or installer.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;

sealed class Lab : Form
{
    readonly string home = AppDomain.CurrentDomain.BaseDirectory;
    readonly string voice;
    readonly Label tag, detail, result;
    readonly Button boot, stop, connect, preview, export, settings, check;
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
    Process vm, action, station;
    bool ready, exiting, isPreview, stopping;
    string fault;
    readonly Color ink = Color.FromArgb(22, 43, 66);
    readonly Color blue = Color.FromArgb(22, 89, 174);
    readonly Color muted = Color.FromArgb(74, 93, 117);
    readonly bool verify;

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool owner;
        using (var mutex = new Mutex(true, @"Local\BoyiAiLabLauncher", out owner)) {
            if (!owner) return 1;
            try {
                using (var view = new Lab(args.Length == 1 && args[0] == "--verify")) {
                    if (view.verify) return view.Smoke();
                    Application.Run(view);
                }
                return 0;
            } finally { mutex.ReleaseMutex(); }
        }
    }

    Lab(bool verifying)
    {
        verify = verifying;
        voice = Path.Combine(home, "voice");
        Text = "博益 AI 客服 · 本地试用";
        Font = new Font("Microsoft YaHei UI", 10);
        ClientSize = new Size(740, 530);
        BackColor = Color.FromArgb(244, 247, 251);
        ForeColor = ink;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScaleDimensions = new SizeF(96F, 96F);
        Caption(this, "博益 AI 客服", 28, 16, 350, 42, 18, true);
        tag = Caption(this, "AI 电话已暂停", 445, 22, 265, 32, 11, true);
        tag.TextAlign = ContentAlignment.MiddleRight;
        tag.ForeColor = muted;
        var a = Section(74, 164);
        Caption(a, "本地知识库", 20, 12, 185, 32, 12, true);
        Caption(a, "http://127.0.0.1:18080/admin/", 382, 12, 282, 32, 10, false).TextAlign = ContentAlignment.MiddleRight;
        detail = Caption(a, "正在检查内存、磁盘和本机端口…", 20, 46, 641, 48, 10, false);
        boot = ButtonAt(a, "启动知识库", 20, 104, 140, true, delegate { StartVm(); });
        stop = ButtonAt(a, "停止知识库", 170, 104, 132, false, delegate { RequestStop(); });
        check = ButtonAt(a, "重新检查", 312, 104, 120, false, delegate { Run("check"); });
        settings = ButtonAt(a, "检索授权", 532, 104, 112, false, delegate { Run("configure"); });
        var b = Section(254, 194);
        Caption(b, "客服联调", 20, 12, 214, 32, 12, true);
        Caption(b, "正式外呼和短信已关闭", 360, 12, 304, 32, 10, false).TextAlign = ContentAlignment.MiddleRight;
        Caption(b, "先在语音工作站完成设备配对，再导入审核问句并配置检索授权。", 20, 46, 648, 28, 10, false);
        connect = ButtonAt(b, "打开语音工作站", 20, 85, 164, true, delegate { OpenStation(); });
        export = ButtonAt(b, "导出发布问句", 194, 85, 152, false, delegate { Run("export"); });
        preview = ButtonAt(b, "连接后台试问", 356, 85, 154, false, delegate {
            if (isPreview) SendStop(action); else Run("preview");
        });
        ButtonAt(b, "使用说明", 532, 85, 112, false, delegate { Guide(); });
        result = Caption(b, "后台试问不会接听电话。手机试接需单独手动开启。", 20, 133, 642, 50, 10, false);
        Caption(this, "请先结束通话，再关闭窗口。正常退出后，整套本地试用环境可随目录移除。", 28, 458, 678, 30, 9, false);
        Caption(this, "本地试用版   /   单线路   /   公网访问关闭", 28, 488, 678, 26, 9, false);
        timer.Interval = 400;
        timer.Tick += delegate { RefreshState(); };
        Shown += delegate { RefreshState(); timer.Start(); Run("check"); };
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (Live(station)) {
                e.Cancel = true;
                result.Text = "请先在语音工作站停止试接并关闭工作站，确认通话已交还手机。";
            } else if (Live(vm) || Live(action)) {
                e.Cancel = true;
                if (!exiting) { exiting = true; RequestStop(); }
            }
        };
    }

    void Guide()
    {
        try {
            using (var help = new Form { Text = "博益 AI 客服 · 使用说明", ClientSize = new Size(700, 540),
                    StartPosition = FormStartPosition.CenterParent, Font = Font }) {
                var text = new TextBox { Multiline = true, ReadOnly = true, Dock = DockStyle.Fill,
                    ScrollBars = ScrollBars.Vertical, WordWrap = true, BackColor = Color.White,
                    Text = File.ReadAllText(Path.Combine(home, "使用说明.txt"), Encoding.UTF8)
                        .Replace(Environment.NewLine, ((char)10).ToString()).Replace(((char)10).ToString(), Environment.NewLine) };
                help.Controls.Add(text);
                text.Select(0, 0);
                help.ShowDialog(this);
            }
        } catch (IOException) { result.Text = "请检查根目录下的使用说明文件。"; }
    }

    Panel Section(int top, int height)
    {
        var panel = new Panel { BackColor = Color.White, Bounds = new Rectangle(28, top, 684, height) };
        Controls.Add(panel);
        return panel;
    }

    Label Caption(Control host, string text, int x, int y, int w, int h, float size, bool bold)
    {
        var label = new Label { Text = text, Bounds = new Rectangle(x,y,w,h),
            Font = new Font(Font.FontFamily, size, bold ? FontStyle.Bold : FontStyle.Regular),
            TextAlign = ContentAlignment.MiddleLeft, ForeColor = bold ? ink : muted,
            AccessibleName = text, UseMnemonic = false };
        host.Controls.Add(label);
        return label;
    }

    Button ButtonAt(Control host, string name, int x, int y, int width, bool primary, EventHandler click)
    {
        var button = new Button { Text = name, AccessibleName = name, FlatStyle = FlatStyle.Flat,
            Bounds = new Rectangle(x,y,width,40), BackColor = primary ? blue : Color.FromArgb(238,244,252),
            ForeColor = primary ? Color.White : ink, UseVisualStyleBackColor = false };
        button.FlatAppearance.BorderSize = 0;
        button.Click += click;
        host.Controls.Add(button);
        return button;
    }

    int Smoke()
    {
        RefreshState();
        return boot.Enabled && !preview.Enabled && !connect.Enabled && !stop.Enabled &&
            File.Exists(Path.Combine(voice, @"runtime\python\python.exe")) &&
            File.Exists(Path.Combine(voice, @".lab-mode")) ? 0 : 1;
    }

    static bool Live(Process p) { return p != null && !p.HasExited; }
    static void SendStop(Process p)
    {
        if (!Live(p)) return;
        try { p.StandardInput.WriteLine("stop"); p.StandardInput.Flush(); } catch (IOException) { }
    }

    Process Spawn(string args, bool window, Action<string> report)
    {
        var path = Path.Combine(voice, window ? "博益语音工作站.exe" : @"runtime\python\python.exe");
        var info = new ProcessStartInfo(path, args) {
            WorkingDirectory = voice, UseShellExecute = false, CreateNoWindow = !window,
            RedirectStandardInput = !window, RedirectStandardOutput = !window, RedirectStandardError = !window
        };
        var cache = Path.Combine(home, "cache");
        Directory.CreateDirectory(cache);
        foreach (string key in new[]{"TEMP", "TMP", "HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME"})
            info.EnvironmentVariables[key] = cache;
        info.EnvironmentVariables["BOYI_AI_LAB"] = "1";
        info.EnvironmentVariables["DOTNET_CLI_HOME"] = cache;
        info.EnvironmentVariables["DOTNET_BUNDLE_EXTRACT_BASE_DIR"] = cache;
        if (!window) info.StandardOutputEncoding = Encoding.UTF8;
        var child = new Process { StartInfo = info };
        if (!window) {
            child.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) {
                if (e.Data != null && IsHandleCreated && !IsDisposed) {
                    try { BeginInvoke((Action)delegate { if (child == vm || child == action) report(e.Data); }); }
                    catch (InvalidOperationException) { }
                }
            };
            child.ErrorDataReceived += delegate { };
        }
        child.Start();
        if (!window) { child.BeginOutputReadLine(); child.BeginErrorReadLine(); }
        return child;
    }

    void Message(string line)
    {
        int split = line.IndexOf('|');
        if (split < 0) return;
        string code = line.Substring(0,split);
        string message = line.Substring(split+1);
        if (code == "PAUSE") fault = message;
        if (code == "READY" || code == "OK") fault = null;
        detail.Text = (code == "BUSY" && fault != null) ? fault : message;
        ready = code == "READY" && !stopping;
        if (code == "PAUSE" && isPreview) SendStop(action);
        RefreshState();
    }

    void StartVm()
    {
        if (Live(vm) || Live(action) || Live(station)) return;
        stopping = ready = false;
        fault = null;
        detail.Text = "正在检查资源…";
        try { vm = Spawn("-B -u -X utf8 -m labcontrol start", false, Message); }
        catch { detail.Text = "无法启动本机环境，请检查包是否完整。"; }
        RefreshState();
    }

    void Run(string verb)
    {
        bool local = verb == "check" && !Live(vm);
        if (Live(action) || (!local && !ready)) return;
        isPreview = verb == "preview";
        try {
            if (local) action = Spawn("-B -u -X utf8 -m labcontrol check", false, Message);
            else {
                result.Text = "正在检查本地检索与设备授权…";
                action = Spawn("-B -u -X utf8 -m workstation.lab " + verb, false, delegate(string text){ result.Text = text; });
            }
        } catch { isPreview = false; result.Text = "无法执行操作，请检查程序文件。"; }
        RefreshState();
    }

    void OpenStation()
    {
        if (!ready || Live(action) || Live(station)) return;
        try {
            station = Spawn("", true, null);
            result.Text = "请在工作站勾选连接后台并核对授权。仅对指定来电开启限时试接。";
        } catch { result.Text = "无法打开语音工作站。"; }
        RefreshState();
    }

    void RequestStop()
    {
        if (Live(station)) { result.Text = "请先结束试接并关闭语音工作站。"; return; }
        stopping = true;
        ready = false;
        if (isPreview) SendStop(action);
        if (Live(vm)) SendStop(vm);
        RefreshState();
    }

    void RefreshState()
    {
        bool guest = Live(vm), busy = Live(action), phone = Live(station);
        if (action != null && !busy) { action.Dispose(); action = null; isPreview = false; }
        if (!guest) {
            if (vm != null) {
                if (fault != null) detail.Text = fault;
                else if (ready) detail.Text = "知识库进程已退出，AI 电话已暂停。";
                else if (vm.ExitCode == 0) detail.Text = "知识库已关闭，AI 电话已暂停。";
                else if (vm.ExitCode != 2) detail.Text = "知识库意外退出，请检查本机状态。";
                vm.Dispose();
                vm = null;
            }
            ready = stopping = false;
        }
        if (!phone && station != null) { station.Dispose(); station = null; }
        if (exiting && !guest && !busy && !phone) { timer.Stop(); BeginInvoke((Action)Close); return; }
        tag.Text = !ready ? "AI 电话已暂停" : phone ? "试接由工作站控制" : "知识库在线 · 未接听";
        tag.ForeColor = !ready ? muted : Color.FromArgb(14,119,91);
        boot.Enabled = !exiting && !guest && !busy && !phone;
        stop.Enabled = !exiting && guest && !phone && (!busy || isPreview) && !stopping;
        check.Enabled = !exiting && !busy && !phone && (!guest || ready);
        check.Text = ready ? "检测检索" : "重新检查";
        settings.Enabled = connect.Enabled = export.Enabled = ready && !busy && !phone && !exiting;
        connect.BackColor = connect.Enabled ? blue : Color.FromArgb(235,240,245);
        boot.BackColor = boot.Enabled ? blue : Color.FromArgb(235,240,245);
        preview.Text = isPreview ? "断开后台试问" : "连接后台试问";
        preview.Enabled = ready && (!busy || isPreview) && !phone && !exiting;
    }
}
