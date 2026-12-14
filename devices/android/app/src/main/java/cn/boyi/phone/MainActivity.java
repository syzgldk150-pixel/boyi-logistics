package cn.boyi.phone;

import android.Manifest;
import android.app.*;
import android.content.*;

import android.hardware.usb.*;
import android.os.*;
import android.view.*;
import android.widget.*;
import android.text.InputType;
import com.hoho.android.usbserial.driver.*;

public class MainActivity extends Activity {
    private EditText url, auth;
    private boolean local;
    private TextView status;
    private LinearLayout box;
    private final Handler ui=new Handler(Looper.getMainLooper());
    private final Runnable tick=new Runnable() {
        public void run(){status.setText(Bridge.status());ui.postDelayed(this,750);}
    };
    private final BroadcastReceiver permission = new BroadcastReceiver(){
        public void onReceive(Context context,Intent i){
            if(i.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED,false)) launch();
            else toast("未授权 USB 连接");
        }
    };
    private void toast(String s){Toast.makeText(this,s,Toast.LENGTH_LONG).show();}
    private void action(String name,Runnable fn){
        Button b=new Button(this); b.setText(name); b.setOnClickListener(v->fn.run()); box.addView(b);
    }
    private void launch(){
        if(!local && (!url.getText().toString().matches("wss://[a-zA-Z0-9.-]+(:[0-9]{1,5})?/voice/v1/device")
            ||auth.length()<32)){toast("请填写 WSS 设备地址和至少 32 位的设备凭据");return;}
        Intent start=new Intent(this,Bridge.class).putExtra("url",local?"":url.getText().toString())
            .putExtra("auth",local?"":auth.getText().toString());
        startForegroundService(start);
        auth.setText("");
    }
    @Override public void onCreate(Bundle state){
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        ScrollView view=new ScrollView(this);
        box=new LinearLayout(this);box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(45,70,45,60);view.addView(box);setContentView(view);
        TextView title=new TextView(this);title.setText("博益物流  /  电话客服");title.setTextSize(23);box.addView(title);
        status=new TextView(this);status.setPadding(0,35,0,35);status.setTextSize(18);box.addView(status);
        action("人工接手当前电话",()->Bridge.take());
        action("仅测试 USB 和蓝牙（不呼叫）",()->attach(true));
        action("开启 60 秒蓝牙配对",()->Bridge.pair());
        url=new EditText(this);url.setHint("wss://主机/voice/v1/device");url.setSingleLine();box.addView(url);
        auth=new EditText(this);auth.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
        auth.setSaveEnabled(false);auth.setHint("设备凭据 · 仅本次运行使用");box.addView(auth);
        String event=getPackageName()+".USB";
        if(Build.VERSION.SDK_INT>=33)registerReceiver(permission,new IntentFilter(event),RECEIVER_NOT_EXPORTED);
        else registerReceiver(permission,new IntentFilter(event));
        action("连接工作台",()->attach(false));
        action("申请短信及通知权限",()->{
            if(Build.VERSION.SDK_INT>=33)requestPermissions(new String[]{Manifest.permission.SEND_SMS,Manifest.permission.POST_NOTIFICATIONS},7);
            else requestPermissions(new String[]{Manifest.permission.SEND_SMS},7);
        });
        action("断开连接",()->stopService(new Intent(this,Bridge.class)));
        TextView note=new TextView(this);
        note.setText("接手时请确认系统通话界面已切到听筒。若未切换，请手动选择听筒。保持工作机供电和网络连接。");
        box.addView(note);
    }
    private void attach(boolean offline){
            if(Bridge.running()){toast("已在运行，请先断开连接");return;}
            local=offline;
            String event=getPackageName()+".USB";
            UsbManager manager=getSystemService(UsbManager.class);
            UsbSerialDriver driver=Bridge.board(manager);
            if(driver==null){toast("请用 OTG 连接唯一的 CP210x 开发板");return;}
            if(manager.hasPermission(driver.getDevice()))launch();
            else manager.requestPermission(driver.getDevice(),PendingIntent.getBroadcast(this,25,
                new Intent(event).setPackage(getPackageName()),PendingIntent.FLAG_MUTABLE|PendingIntent.FLAG_UPDATE_CURRENT));
    }
    @Override protected void onResume(){super.onResume();ui.post(tick);}
    @Override protected void onPause(){ui.removeCallbacks(tick);super.onPause();}
    @Override protected void onDestroy(){unregisterReceiver(permission);super.onDestroy();}
}
