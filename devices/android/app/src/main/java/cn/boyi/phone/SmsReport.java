package cn.boyi.phone;

import android.app.Activity;
import android.content.*;
import android.telephony.SmsMessage;

// Each part has a unique PendingIntent. Never repeat an SMS after a lost receipt.
public class SmsReport extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent i){
        String id=i.getStringExtra("id");
        int n=i.getIntExtra("parts",0), k=i.getIntExtra("part",-1);
        if(id==null||k<0||k>=n)return;
        boolean sent=i.getAction().endsWith(".SENT");
        boolean ok=getResultCode()==Activity.RESULT_OK;
        if(!sent){
            try {
                SmsMessage m=SmsMessage.createFromPdu(i.getByteArrayExtra("pdu"),i.getStringExtra("format"));
                if(m==null || m.getStatus()!=0)return;
                ok=true;
            }catch(RuntimeException e){return;}
        }
        SharedPreferences p=c.getSharedPreferences("requests",0);
        String key=id+(sent?".sent.":".delivered.");
        if(!ok){Bridge.event("SMS "+id+" FAILED");return;}
        p.edit().putBoolean(key+k,true).commit();
        for(int j=0;j<n;j++)if(!p.getBoolean(key+j,false))return;
        Bridge.event("SMS "+id+(sent?" SENT":" DELIVERED"));
    }
}
