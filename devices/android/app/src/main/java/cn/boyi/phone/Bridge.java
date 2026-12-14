package cn.boyi.phone;

import android.Manifest;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.hardware.usb.*;
import android.os.*;
import android.telephony.*;
import android.util.Base64;
import com.hoho.android.usbserial.driver.*;
import com.hoho.android.usbserial.util.SerialInputOutputManager;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;
import okhttp3.*;

public class Bridge extends Service {
    private static volatile Bridge live;
    private static volatile String hint="未启动";
    private final OkHttpClient client=new OkHttpClient.Builder().pingInterval(10,TimeUnit.SECONDS)
        .followRedirects(false).retryOnConnectionFailure(false).build();
    private final ScheduledExecutorService io=Executors.newSingleThreadScheduledExecutor();
    private final StringBuilder line=new StringBuilder();
    private volatile boolean online,closed,manual,inCall;
    private volatile long lastFrame,retryAt;
    private String endpoint,auth;
    private volatile WebSocket socket;
    private UsbSerialPort port;
    private SerialInputOutputManager reader;
    private PowerManager.WakeLock wake;
    static boolean running(){return live!=null;}
    static String status(){return hint;}
    static void take(){Bridge b=live;if(b!=null&&b.inCall){b.manual=true;b.io.execute(()->b.write("TAKE"));}}
    static void pair(){Bridge b=live;if(b!=null)b.io.execute(()->b.write("PAIR"));}
    static void event(String msg){Bridge b=live;if(b!=null)b.send(msg);}
    static UsbSerialDriver board(UsbManager manager){
        UsbSerialDriver match=null;
        for(UsbSerialDriver d:UsbSerialProber.getDefaultProber().findAllDrivers(manager)){
            if(d.getDevice().getVendorId()!=0x10c4||d.getDevice().getProductId()!=0xea60)continue;
            if(match!=null)return null;
            match=d;
        }
        return match;
    }
    private boolean smsReady(){
        return checkSelfPermission(Manifest.permission.SEND_SMS)==PackageManager.PERMISSION_GRANTED
            &&SubscriptionManager.isValidSubscriptionId(SubscriptionManager.getDefaultSmsSubscriptionId())
            &&getSystemService(TelephonyManager.class).getSimState()==TelephonyManager.SIM_STATE_READY;
    }
    @Override public IBinder onBind(Intent i){return null;}
    @Override public int onStartCommand(Intent i,int flags,int start){
        if(live!=null)return START_NOT_STICKY;
        NotificationManager nm=getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("line","客服线路",NotificationManager.IMPORTANCE_DEFAULT));
        PendingIntent open=PendingIntent.getActivity(this,0,new Intent(this,MainActivity.class),PendingIntent.FLAG_IMMUTABLE);
        startForeground(17,new Notification.Builder(this,"line").setSmallIcon(android.R.drawable.stat_sys_phone_call)
            .setContentTitle("博益物流 · 电话客服").setContentText("点击查看线路或接手通话").setContentIntent(open).build());
        live=this;endpoint=i.getStringExtra("url");auth=i.getStringExtra("auth");
        wake=getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,"Boyi:Phone");
        wake.acquire();
        io.execute(()->{
            try{
                UsbManager m=getSystemService(UsbManager.class);
                UsbSerialDriver d=board(m); if(d==null)throw new IOException();
                port=d.getPorts().get(0);port.open(m.openDevice(d.getDevice()));
                port.setParameters(1500000,8,UsbSerialPort.STOPBITS_1,UsbSerialPort.PARITY_NONE);
                reader=new SerialInputOutputManager(port,new SerialInputOutputManager.Listener(){
                    public void onNewData(byte[] bytes){
                        for(byte b:bytes){
                            if(b=='\n'){
                                String s=line.toString();line.setLength(0);
                                if(s.startsWith("@"))frame(s.substring(1));
                            }else if(line.length()<1024)line.append((char)b);
                        }
                    }
                    public void onRunError(Exception e){stopSelf();}
                });
                reader.start(); hint="USB 已连接，等待开发板";
                io.scheduleWithFixedDelay(this::pulse,0,2,TimeUnit.SECONDS);
            }catch(Exception e){stopSelf();}
        });
        return START_NOT_STICKY;
    }
    private void send(String s){
        WebSocket w=socket;
        if(online&&w!=null&&(w.queueSize()>128000||!w.send(s)))w.cancel();
    }
    private void write(String s){
        try{port.write(("@"+s+"\n").getBytes(StandardCharsets.US_ASCII),400);}
        catch(Exception e){stopSelf();}
    }
    private void frame(String s){
        if(s.startsWith("STATE ")){
            inCall=s.startsWith("STATE 1 1");
            if(!inCall)manual=false;
            lastFrame=SystemClock.elapsedRealtime();
            boolean ready=smsReady();
            hint=(endpoint.isEmpty()?"USB 测试模式":online?"后台在线":"后台离线")+"  ·  "+(s.startsWith("STATE 1 ")?"蓝牙已连接":"等待蓝牙")+"\n"
                +(manual?"人工接手，请检查听筒":s.startsWith("STATE 1 1")?"线路占用":"线路空闲")+"  ·  "+(ready?"短信已授权":"短信未就绪");
            send(s+" "+(ready?1:0));return;
        }
        if(s.equals("END")||s.equals("MISSED")||s.equals("LOST"))manual=false;
        if(s.equals("ACTIVE"))inCall=true;
        if(s.equals("TAKEN"))manual=true;
        send(s);
    }
    private void drop(WebSocket w){
        if(socket!=w)return;
        online=false;socket=null;retryAt=SystemClock.elapsedRealtime()+5000;
        if(!closed)io.execute(()->write("TAKE"));
    }
    private void pulse(){
        if(closed)return;
        write("PING");
        if(lastFrame>0&&SystemClock.elapsedRealtime()-lastFrame>7000){stopSelf();return;}
        if(endpoint.isEmpty()||socket!=null||SystemClock.elapsedRealtime()<retryAt)return;
        Request r=new Request.Builder().url(endpoint).header("Authorization","Bearer "+auth).build();
        socket=client.newWebSocket(r,new WebSocketListener(){
            public void onOpen(WebSocket w, Response r){if(w==socket)online=true;}
            public void onMessage(WebSocket w,String msg){
                if(w==socket && online && msg.length()<=3000)io.execute(()->{
                    if(w==socket&&online&&!closed)command(msg);
                });
            }
            public void onClosed(WebSocket w,int code,String s){drop(w);}
            public void onClosing(WebSocket w,int code,String s){w.close(1000,null);drop(w);}
            public void onFailure(WebSocket w,Throwable e,Response r){drop(w);}
        });
    }
    private void command(String msg){
        if(msg.contains("\n")||msg.contains("\r"))return;
        if(msg.equals("CHECK")){write("PING");return;}
        if(msg.equals("ANSWER")||msg.equals("STOP")||msg.equals("HANG")||msg.matches("DRAIN [0-9]{1,9}")||msg.matches("PLAY [A-Za-z0-9+/=]{1,860}")){
            if(!manual)write(msg);
            return;
        }
        String[] f=msg.split(" ");
        if(f.length<3||!f[1].matches("[0-9a-f]{32}")||!f[2].matches("1[3-9][0-9]{9}"))return;
        SharedPreferences p=getSharedPreferences("requests",0);
        if(p.contains(f[1])||!p.edit().putBoolean(f[1],true).commit()){send("ERROR DUPLICATE");return;}
        if(f[0].equals("DIAL")&&f.length==3&&!manual){write("DIAL "+f[2]);return;}
        if(!f[0].equals("SMS")||f.length!=4)return;
        try{
            if(!smsReady()){send("SMS "+f[1]+" FAILED");return;}
            String body=new String(Base64.decode(f[3],Base64.NO_WRAP),StandardCharsets.UTF_8);
            if(body.length()>300||!body.startsWith("【博益物流】"))throw new IllegalArgumentException();
            int sub=SubscriptionManager.getDefaultSmsSubscriptionId();
            SmsManager m=SmsManager.getSmsManagerForSubscriptionId(sub);
            ArrayList<String> parts=m.divideMessage(body);
            ArrayList<PendingIntent> sent=new ArrayList<>(), delivered=new ArrayList<>();
            for(int k=0;k<parts.size();k++){
                sent.add(report(f[1],"SENT",k,parts.size()));
                delivered.add(report(f[1],"DELIVERED",k,parts.size()));
            }
            m.sendMultipartTextMessage(f[2],null,parts,sent,delivered);
        }catch(RuntimeException e){send("SMS "+f[1]+" UNKNOWN");}
    }
    private PendingIntent report(String id,String kind,int k,int count){
        Intent i=new Intent(this,SmsReport.class).setAction(getPackageName()+"."+id+"."+k+"."+kind)
            .putExtra("id",id).putExtra("part",k).putExtra("parts",count);
        return PendingIntent.getBroadcast(this,k,i,PendingIntent.FLAG_ONE_SHOT|PendingIntent.FLAG_MUTABLE);
    }
    @Override public void onDestroy(){
        closed=true;online=false;live=null;hint="已断开，请检查 USB 和设备授权";
        if(socket!=null)socket.cancel();
        io.shutdownNow();
        if(reader!=null)reader.stop();
        try{if(port!=null)port.close();}catch(IOException ignored){}
        if(wake!=null&&wake.isHeld())wake.release();
        super.onDestroy();
    }
}
