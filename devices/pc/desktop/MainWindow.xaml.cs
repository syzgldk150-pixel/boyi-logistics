using Microsoft.Win32;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace BoyiVoice;
public partial class MainWindow : Window
{
    readonly string root = Directory.GetParent(AppContext.BaseDirectory.TrimEnd('\\'))!.FullName;
    readonly Mutex single = new(false, @"Local\BoyiVoicePortable");
    readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromSeconds(1) };
    Process? child;
    IntPtr job;
    bool ready, running, ownsMutex;
    DateTime? deadline;
    DateTime lastTick;
    readonly bool verify = Environment.GetCommandLineArgs().Contains("--verify");

    [DllImport("kernel32.dll")] static extern IntPtr CreateJobObject(IntPtr security, string? name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int kind, IntPtr info, int length);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);

    public MainWindow()
    {
        InitializeComponent();
        if (verify) { WindowStartupLocation = WindowStartupLocation.Manual; Left = -12000; ShowActivated = false; ShowInTaskbar = false; }
        Loaded += (_, _) => {
            try { ownsMutex = single.WaitOne(0); } catch (AbandonedMutexException) { ownsMutex = true; }
            if (!ownsMutex) { MessageBox.Show("语音工作站已打开。"); Close(); return; }
            SystemEvents.PowerModeChanged += PowerChanged;
            SystemEvents.SessionSwitch += SessionChanged;
            timer.Tick += Tick;
            timer.Start();
            Boot();
        };
        Closed += (_, _) => {
            timer.Stop();
            SystemEvents.PowerModeChanged -= PowerChanged;
            SystemEvents.SessionSwitch -= SessionChanged;
            ShutdownEngine();
            if (ownsMutex) single.ReleaseMutex();
            single.Dispose();
        };
        Online.Checked += (_, _) => Consent.IsChecked = false;
        Online.Unchecked += (_, _) => Consent.IsChecked = false;
        Caller.PasswordChanged += (_, _) => Consent.IsChecked = false;
    }
    void SessionChanged(object sender, SessionSwitchEventArgs e)
    {
        if (e.Reason == SessionSwitchReason.SessionLock) Dispatcher.InvokeAsync(Disarm);
    }
    void PowerChanged(object sender, PowerModeChangedEventArgs e)
    {
        if (e.Mode == PowerModes.Suspend || e.Mode == PowerModes.Resume) Dispatcher.InvokeAsync(Disarm);
    }
    void Disarm() { if (running) StopClick(this, new RoutedEventArgs()); }
    void Tick(object? sender, EventArgs e)
    {
        var now = DateTime.UtcNow;
        if (lastTick != default && (now - lastTick).TotalSeconds > 7) Disarm();
        lastTick = now;
        if (deadline is DateTime end) {
            var left = end - now;
            if (left.TotalSeconds <= 0) Disarm();
            else Device.Text = "仅指定来电　·　剩余 " + left.ToString(@"mm\:ss") + "　·　外呼和短信关闭";
        }
    }
    void Boot()
    {
        ready = running = false;
        Update();
        try {
            Directory.CreateDirectory(Path.Combine(root, "cache"));
            job = CreateJobObject(IntPtr.Zero, null);
            int len = IntPtr.Size == 8 ? 144 : 112;
            var info = Marshal.AllocHGlobal(len);
            try {
                Marshal.Copy(new byte[len], 0, info, len);
                Marshal.WriteInt32(info, 16, 0x2000); // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if (job == IntPtr.Zero || !SetInformationJobObject(job, 9, info, len)) throw new IOException();
            } finally { Marshal.FreeHGlobal(info); }
            var start = new ProcessStartInfo(Path.Combine(root, "runtime","python","python.exe"), "-B -X utf8 -u -m workstation") {
                WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardInputEncoding = new UTF8Encoding(false)
            };
            start.Environment["TEMP"] = start.Environment["TMP"] = Path.Combine(root,"cache");
            var p = new Process { StartInfo = start, EnableRaisingEvents = true };
            child = p;
            p.OutputDataReceived += (_, e) => { if (e.Data != null) Dispatcher.InvokeAsync(() => { if (p == child) Receive(e.Data); }); };
            p.ErrorDataReceived += (_, _) => { }; // Never persist stack traces, input or third-party output.
            p.Exited += (_, _) => Dispatcher.InvokeAsync(() => {
                if (p != child) return;
                ready = running = false; Update();
                Status.Text = "引擎已退出，接听关闭。请检查文件后在诊断页重启。";
            });
            p.Start();
            if (!AssignProcessToJobObject(job, p.Handle)) { p.Kill(); throw new IOException(); }
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
        } catch { ShutdownEngine(); Status.Text = "无法启动独立引擎，请确认文件已完整解压。"; }
    }
    void ShutdownEngine()
    {
        var p = child;
        child = null;
        try { if (p != null && !p.HasExited) { p.StandardInput.WriteLine("{\"action\":\"exit\"}"); p.WaitForExit(2700); } } catch {}
        if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
        p?.Dispose();
    }
    void Receive(string line)
    {
        try {
            using var json = JsonDocument.Parse(line);
            string kind = json.RootElement.GetProperty("event").GetString() ?? "";
            string text = json.RootElement.GetProperty("text").GetString() ?? "";
            switch (kind) {
                case "ready":
                    ready = true; Hardware.Text = "语音引擎就绪　·　" + text;
                    Status.Text = "就绪　·　" + text;
                    if (verify) Dispatcher.InvokeAsync(() => Start(new { action = "check" }));
                    break;
                case "status": case "error": Status.Text = text; break;
                case "diagnosis": Report.Text = text; Status.Text = "设备检查完成"; break;
                case "armed": deadline ??= DateTime.UtcNow.AddMinutes(30); Status.Text = text; break;
                case "partial": Partial.Text = text; break;
                case "assistant": case "user":
                    Latest.Text = (kind == "user" ? "来电人　" : "客服　") + text;
                    History.AppendText(Latest.Text + Environment.NewLine);
                    if (History.Text.Length > 12000) History.Text = History.Text[^10000..];
                    History.ScrollToEnd(); Partial.Text = ""; break;
                case "idle":
                    running = false; deadline = null;
                    Device.Text = "自动接听关闭　·　正式外呼与短信关闭";
                    if (verify) Dispatcher.InvokeAsync(Snapshot, DispatcherPriority.ApplicationIdle);
                    break;
            }
            Update();
        } catch (JsonException) { /* Ignore non-protocol third-party progress messages. */ }
    }
    void Snapshot()
    {
        for (int i = 0; i < Nav.Items.Count; i++) {
            Nav.SelectedIndex = i; UpdateLayout();
            var bmp = new RenderTargetBitmap((int)ActualWidth, (int)ActualHeight, 96,96,PixelFormats.Pbgra32);
            bmp.Render(this);
            var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bmp));
            using var file = File.Create(Path.Combine(root,"cache","view"+i+".png"));
            encoder.Save(file);
        }
        Close();
    }
    void Update()
    {
        foreach (var item in FindButtons(Pages)) if (item.Tag as string == "run") item.IsEnabled = ready && !running;
        Stop.IsEnabled = running;
        Online.IsEnabled = Caller.IsEnabled = Consent.IsEnabled = !running;
    }
    static IEnumerable<Button> FindButtons(DependencyObject obj)
    {
        foreach (var item in LogicalTreeHelper.GetChildren(obj)) {
            if (item is Button button) yield return button;
            else if (item is DependencyObject child) foreach (var b in FindButtons(child)) yield return b;
        }
    }
    void Navigate(object sender, SelectionChangedEventArgs e)
    {
        if (Pages == null) return;
        for (int i = 0; i < Pages.Children.Count; i++)
            Pages.Children[i].Visibility = Nav.SelectedIndex == i ? Visibility.Visible : Visibility.Collapsed;
        Scroll.ScrollToTop();
    }
    void Start(object options)
    {
        if (!ready || running || child == null) return;
        try {
            running = true; Update(); child.StandardInput.WriteLine(JsonSerializer.Serialize(options));
        } catch { running = ready = false; Update(); Status.Text = "无法联系语音引擎，请重启引擎。"; }
    }
    void StopClick(object sender, RoutedEventArgs e)
    {
        deadline = null;
        Status.Text = "正在停止，请在手机上确认通话状态…";
        try { child?.StandardInput.WriteLine("{\"action\":\"stop\"}"); } catch { ShutdownEngine(); }
    }
    void CheckClick(object sender,RoutedEventArgs e) => Start(new { action = "check" });
    void MicClick(object sender,RoutedEventArgs e) { Nav.SelectedIndex = 3; Start(new {action = "mic"}); }
    void PhoneTab(object sender,RoutedEventArgs e) => Nav.SelectedIndex = 2;
    void PreviewClick(object sender,RoutedEventArgs e) => Start(new {action = "speak", text = "您好，我是博益物流智能客服。这是离线演练，不录音。您可以体验模拟查单。"});
    void SpeakClick(object sender,RoutedEventArgs e) { if (Prompt.Text.Trim() != "") Start(new {action = "speak", text = Prompt.Text}); }
    void AskClick(object sender,RoutedEventArgs e) { if (Prompt.Text.Trim() != "") Start(new {action = "text", text = Prompt.Text}); }
    void ClearClick(object sender,RoutedEventArgs e) { Latest.Text = Partial.Text = ""; History.Clear(); }
    void ArmClick(object sender,RoutedEventArgs e)
    {
        if (!Regex.IsMatch(Caller.Password, @"^(?:\+?86)?1[3-9][0-9]{9}$") || Consent.IsChecked != true) {
            Status.Text = "请填写完整的来电手机号，并确认测试许可。"; return;
        }
        Start(new { action = "phone", caller = Caller.Password, online = Online.IsChecked == true });
        Caller.Clear(); Online.IsChecked = Consent.IsChecked = false;
    }
    void PairClick(object sender,RoutedEventArgs e)
    {
        Start(new { action = "pair", url = Endpoint.Text, code = Code.Password }); Code.Clear();
    }
    void ForgetClick(object sender,RoutedEventArgs e) => Start(new {action = "forget"});
    void RestartClick(object sender,RoutedEventArgs e) { if (!running) { ShutdownEngine(); Boot(); } }
}
