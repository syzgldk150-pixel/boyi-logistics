// ESP-IDF 5.4, classic Bluetooth HF. The USB host owns all call decisions.
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "driver/uart.h"
#include "esp_timer.h"
#include "esp_bt.h"
#include "esp_bt_main.h"
#include "esp_gap_bt_api.h"
#include "esp_hf_client_api.h"
#include "mbedtls/base64.h"
#include "nvs_flash.h"
#include "nvs.h"

#define UART_PORT UART_NUM_0
#define CAP 16384
static QueueHandle_t reports;
static esp_bd_addr_t peer;
static volatile bool linked, active, owned, handoff, lost;
static volatile bool invalid_rx;
static size_t played_len;
static volatile int setup, rate;
static volatile uint32_t pair_until, heartbeat, last_dial;
static portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;
static unsigned char audio[CAP];
static size_t head, used;
static unsigned drain;

typedef struct {
    unsigned len;
    char text[72];
    uint8_t rx[320], tx[320];
} report_t;

// Preserve the original phone when temporarily using a second HFP gateway.
// Only the public Bluetooth address of the primary is stored here. The BT
// stack owns its bonds. Trial mode is never restored automatically at boot.
static esp_bd_addr_t primary;
static bool has_primary;
static volatile bool trial, reconnect;
static volatile uint32_t setup_ended;
static bool same_peer(const uint8_t *a, const uint8_t *b) {
    return !memcmp(a,b,sizeof(esp_bd_addr_t));
}
static bool primary_address(bool save) {
    nvs_handle_t store;
    if(nvs_open("voice_line",save?NVS_READWRITE:NVS_READONLY,&store)!=ESP_OK) return false;
    size_t n=sizeof(primary);
    esp_err_t rc=save?nvs_set_blob(store,"primary",primary,n):nvs_get_blob(store,"primary",primary,&n);
    if(save && rc==ESP_OK) rc=nvs_commit(store);
    nvs_close(store);
    return rc==ESP_OK && n==sizeof(primary);
}
static int bonded(esp_bd_addr_t *list) {
    int count=esp_bt_gap_get_bond_device_num();
    if(count<1 || count>2) return 0;
    return esp_bt_gap_get_bond_device_list(&count,list)==ESP_OK ? count:0;
}
static bool select_peer(esp_bd_addr_t out) {
    esp_bd_addr_t addresses[2];
    int count=bonded(addresses);
    if(!has_primary && count!=1) return false;
    if(trial && count!=2) return false;
    for(int i=0;i<count;++i) {
        if(has_primary && same_peer(addresses[i],primary)==trial) continue;
        memcpy(out,addresses[i],sizeof(esp_bd_addr_t));
        return true;
    }
    return false;
}
static uint32_t now_ms(void) { return (uint32_t)(esp_timer_get_time()/1000); }
static void report(const char *event) {
    report_t r = {0};
    snprintf(r.text, sizeof(r.text), "%s", event);
    if (!xQueueSend(reports, &r, 0)) lost = true;
}
static void info(void) {
    char msg[48];
    snprintf(msg,sizeof(msg),"PROFILE %s %d %d",trial?"TEST":"MAIN",
             esp_bt_gap_get_bond_device_num(),!!pair_until);
    report(msg);
}
static void set_pair_window(bool open) {
    pair_until=open?now_ms()+60000:0;
    esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE,
        open?ESP_BT_GENERAL_DISCOVERABLE:ESP_BT_NON_DISCOVERABLE);
}
static void switch_profile(bool testing, bool pair) {
    if(active || setup || owned || rate || (linked && testing && !trial)) {
        report("ERROR BUSY");
        return;
    }
    esp_bd_addr_t list[2];
    int count=bonded(list);
    if(testing) {
        if(!has_primary && count==1) {
            memcpy(primary,list[0],sizeof(primary));
            has_primary=primary_address(true);
        }
        if(!has_primary || !count ||
           (!same_peer(list[0],primary) && (count!=2 || !same_peer(list[1],primary)))) {
            report("ERROR PRIMARY");
            return;
        }
    }
    if(linked && trial!=testing) esp_hf_client_disconnect(peer);
    trial=testing;
    set_pair_window(testing && pair && count==1 && !linked);
    reconnect=true;
    info();
}
static void clear_audio(void) {
    portENTER_CRITICAL(&lock);
    head = used = drain = played_len = 0;
    portEXIT_CRITICAL(&lock);
}
// Record the actual uplink samples consumed by the HF callback, including silence.
static uint8_t played[320];
static uint32_t outgoing(uint8_t *buf, uint32_t n) {
    if (n > sizeof(played) || !active || !owned || handoff) return 0;
    unsigned complete = 0;
    portENTER_CRITICAL(&lock);
    size_t count = used < n ? used : n;
    for (size_t i=0;i<count;i++) buf[i] = audio[(head+i)%CAP];
    head = (head+count)%CAP;
    used -= count;
    memset(buf+count, 0, n-count);
    memcpy(played, buf, n);
    played_len = n;
    if (!used && drain && !count) { complete=drain; drain=0; }
    portEXIT_CRITICAL(&lock);
    if (complete) {
        char msg[32];
        snprintf(msg, sizeof(msg), "DONE %u", complete);
        report(msg);
    }
    return n;
}
static void incoming(const uint8_t *buf, uint32_t n) {
    if (!owned || !active || handoff || !rate) return;
    // CVSD can deliver an empty receive slot. Keep the uplink running.
    if (!n) { esp_hf_client_outgoing_data_ready(); return; }
    if (n>sizeof(played) || (n%2)) { invalid_rx=true; return; }
    report_t r = {.len=n};
    memcpy(r.rx,buf,n);
    portENTER_CRITICAL(&lock);
    if (played_len==n) memcpy(r.tx,played,n);
    played_len=0;
    portEXIT_CRITICAL(&lock);
    if (!xQueueSend(reports,&r,0)) lost=true;
    esp_hf_client_outgoing_data_ready();
}
static void release_to_phone(void) {
    handoff=true;
    owned=false;
    clear_audio();
    if (rate && esp_hf_client_disconnect_audio(peer)!=ESP_OK) report("ERROR ROUTE");
    else if (!rate) report("TAKEN");
}
static void hf_event(esp_hf_client_cb_event_t event, esp_hf_client_cb_param_t *p) {
    switch(event) {
    case ESP_HF_CLIENT_CONNECTION_STATE_EVT:
        if (p->conn_stat.state==ESP_HF_CLIENT_CONNECTION_STATE_SLC_CONNECTED) {
            // An already bonded private phone must never inherit a work session.
            if((has_primary && same_peer(p->conn_stat.remote_bda,primary)==trial) ||
               (!has_primary && esp_bt_gap_get_bond_device_num()>1)) {
                esp_hf_client_disconnect(p->conn_stat.remote_bda);
                return;
            }
            memcpy(peer,p->conn_stat.remote_bda,6);
            linked=true;
            esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE,ESP_BT_NON_DISCOVERABLE);
            report("LINK");
        } else if (p->conn_stat.state==ESP_HF_CLIENT_CONNECTION_STATE_DISCONNECTED) {
            linked=owned=active=handoff=false;
            setup_ended=0; rate=setup=0; clear_audio(); report("LOST");
        }
        break;
    case ESP_HF_CLIENT_CIND_CALL_SETUP_EVT: {
        int old=setup;
        setup=p->call_setup.status;
        if (setup==1 && !active && old!=1) {
            if (owned) { owned=false; report("ERROR COLLISION"); }
            report("RING");
        }
        // Some phones clear CALLSETUP before reporting CALL_IN_PROGRESS.
        if(setup) setup_ended=0;
        else if(old && !active) setup_ended=now_ms();
        break;
    }
    case ESP_HF_CLIENT_CLIP_EVT:
        if (!active && p->clip.number) {
            char msg[52]; snprintf(msg,sizeof(msg),"NUMBER %.32s",p->clip.number);
            report(msg);
        }
        break;
    case ESP_HF_CLIENT_CIND_CALL_EVT:
        if (p->call.status==ESP_HF_CALL_STATUS_CALL_IN_PROGRESS) {
            if (!active) {
                active=true; setup_ended=0;
                if (owned && !handoff) {
                    report("ACTIVE");
                    if (!rate) esp_hf_client_connect_audio(peer);
                } else {
                    report("MANUAL");
                    if(trial && rate) esp_hf_client_disconnect_audio(peer);
                }
            }
        } else if (active) {
            active=owned=handoff=false; setup=0; clear_audio(); report("END");
        }
        break;
    case ESP_HF_CLIENT_AUDIO_STATE_EVT:
        if (p->audio_stat.state>=ESP_HF_CLIENT_AUDIO_STATE_CONNECTED) {
            rate=p->audio_stat.state==ESP_HF_CLIENT_AUDIO_STATE_CONNECTED_MSBC ? 16000:8000;
            if(trial && active && !owned) {
                esp_hf_client_disconnect_audio(peer);
                break;
            }
            if (esp_hf_client_register_data_callback(incoming,outgoing)!=ESP_OK) {
                report("ERROR CALLBACK");
                break;
            }
            report(rate==8000?"RATE 8000":"RATE 16000");
        } else if (p->audio_stat.state==ESP_HF_CLIENT_AUDIO_STATE_DISCONNECTED) {
            rate=0;
            if (active && (owned || handoff)) {
                owned=false; handoff=true; clear_audio(); report("TAKEN");
            }
        }
        break;
    default: break;
    }
}
static void pairing(esp_bt_gap_cb_event_t evt, esp_bt_gap_cb_param_t *p) {
    if (evt==ESP_BT_GAP_CFM_REQ_EVT)
        esp_bt_gap_ssp_confirm_reply(p->cfm_req.bda,pair_until && now_ms()<pair_until);
    if (evt==ESP_BT_GAP_AUTH_CMPL_EVT && p->auth_cmpl.stat==ESP_BT_STATUS_SUCCESS &&
        (!has_primary || same_peer(p->auth_cmpl.bda,primary)!=trial)) {
        set_pair_window(false);
    }
}
// Only the UART task calls this decoder. Keep the buffers off the main stack.
static uint8_t pcm[640];
static size_t decode_audio(const char *payload) {
    size_t n=0;
    if(mbedtls_base64_decode(pcm,sizeof(pcm),&n,(const uint8_t *)payload,strlen(payload)) || !n || n%2) {
        report("ERROR PLAY_FRAME");
        return 0;
    }
    return n;
}
static void loopback(const char *payload) {
    // Exercise the real UART decoder, queue and duplex encoder, never SCO.
    // Neither this synthetic signal nor any captured samples enter the call.
    if(!trial || !linked || active || setup || owned || handoff || rate) {
        report("ERROR BUSY");
        return;
    }
    size_t n=decode_audio(payload);
    if(!n) return;
    static report_t r;
    r.text[0]='L';
    for(size_t i=0;i<n;i+=sizeof(r.rx)) {
        r.len=n-i>sizeof(r.rx)?sizeof(r.rx):n-i;
        memcpy(r.rx,pcm+i,r.len);
        memcpy(r.tx,pcm+i,r.len);
        if(!xQueueSend(reports,&r,0)) { lost=true; return; }
    }
}
static void command(char *s) {
    if (!strcmp(s,"PING")) {
        heartbeat=now_ms();
        char msg[48]; snprintf(msg,sizeof(msg),"STATE %d %d %d",linked,!!(active||owned||setup),rate);
        report(msg); return;
    }
    if (!strcmp(s,"PAIR") && !linked && !esp_bt_gap_get_bond_device_num()) {
        set_pair_window(true);
        return;
    }
    if (!strcmp(s,"INFO")) { info(); return; }
    if (!strcmp(s,"TESTPAIR")) { switch_profile(true,true); return; }
    if (!strcmp(s,"TEST")) { switch_profile(true,false); return; }
    if (!strcmp(s,"MAIN")) { switch_profile(false,false); return; }
    if (!strncmp(s,"LOOP ",5)) { loopback(s+5); return; }
    if (!linked) return;
    if (trial && (!strncmp(s,"DIAL ",5) || !strcmp(s,"ANSWER"))) {
        report("ERROR TEST_ONLY"); return;
    }
    if (!strcmp(s,"TAKE") && active && owned) { release_to_phone(); return; }
    if (!strcmp(s,"STOP")) { clear_audio(); return; }
    if (!heartbeat || now_ms()-heartbeat>5500) return;
    if (!strncmp(s,"DIAL ",5) && !active && !setup && !owned && !handoff
        && strlen(s+5)==11 && s[5]=='1' && s[6]>='3' && s[6]<='9' && strspn(s+5,"0123456789")==11) {
        owned=true; last_dial=now_ms();
        if(esp_hf_client_dial(s+5)!=ESP_OK) {owned=false; report("ERROR DIAL");}
    } else if (!strcmp(s,trial?"TESTANSWER":"ANSWER") && !active && setup==1 && !owned) {
        owned=true; last_dial=now_ms();
        if (esp_hf_client_answer_call()!=ESP_OK) {owned=false; report("ERROR ANSWER");}
    } else if (!strcmp(s,"HANG") && owned && !handoff && (active || setup>1)) {
        if(esp_hf_client_reject_call()!=ESP_OK) report("ERROR HANG");
    } else if (owned && active && !handoff && !strncmp(s,"PLAY ",5)) {
        size_t n=decode_audio(s+5);
        if(!n) return;
        portENTER_CRITICAL(&lock);
        bool full=used+n>CAP;
        if (!full) {
            for(size_t i=0;i<n;i++) audio[(head+used+i)%CAP]=pcm[i];
            used+=n;
        }
        portEXIT_CRITICAL(&lock);
        if(full) { clear_audio(); report("ERROR PLAY_FULL"); }
    } else if (owned && active && !strncmp(s,"DRAIN ",6)) {
        unsigned id=strtoul(s+6,NULL,10);
        portENTER_CRITICAL(&lock); drain=id; portEXIT_CRITICAL(&lock);
    } else if (!strncmp(s,"DIAL ",5) || !strcmp(s,"ANSWER")) report("ERROR BUSY");
}
static void send_reports(void *arg) {
    report_t r;
    char line[960];
    for (;;) {
        if (!xQueueReceive(reports,&r,portMAX_DELAY)) continue;
        if (r.len) {
            size_t n=0;
            memcpy(line,r.text[0]=='L'?"@ECO ":"@PCM ",5);
            uint8_t pair[640]; memcpy(pair,r.rx,r.len); memcpy(pair+r.len,r.tx,r.len);
            mbedtls_base64_encode((uint8_t*)line+5,sizeof(line)-6,&n,pair,r.len*2);
            line[5+n]='\n';
            uart_write_bytes(UART_PORT,line,6+n);
        } else {
            int n=snprintf(line,sizeof(line),"@%s\n",r.text);
            uart_write_bytes(UART_PORT,line,n);
        }
    }
}
void app_main(void) {
    ESP_ERROR_CHECK(nvs_flash_init());
    has_primary=primary_address(false);
    uart_config_t cfg={.baud_rate=1500000,.data_bits=UART_DATA_8_BITS,.parity=UART_PARITY_DISABLE,
                       .stop_bits=UART_STOP_BITS_1,.flow_ctrl=UART_HW_FLOWCTRL_DISABLE,.source_clk=UART_SCLK_DEFAULT};
    ESP_ERROR_CHECK(uart_param_config(UART_PORT,&cfg));
    ESP_ERROR_CHECK(uart_driver_install(UART_PORT,8192,4096,0,NULL,0));
    // Leave 80 bytes of FIFO headroom while Bluetooth is servicing SCO.
    ESP_ERROR_CHECK(uart_set_rx_full_threshold(UART_PORT,48));
    reports=xQueueCreate(36,sizeof(report_t));
    if (!reports || xTaskCreate(send_reports,"usb-tx",5120,NULL,6,NULL)!=pdPASS) abort();
    esp_bt_controller_config_t bt=BT_CONTROLLER_INIT_CONFIG_DEFAULT();
    bt.bt_sco_datapath=BTDM_CONTROLLER_SCO_DATA_PATH_HCI;
    ESP_ERROR_CHECK(esp_bt_controller_init(&bt));
    ESP_ERROR_CHECK(esp_bt_controller_enable(ESP_BT_MODE_CLASSIC_BT));
    ESP_ERROR_CHECK(esp_bluedroid_init());
    ESP_ERROR_CHECK(esp_bluedroid_enable());
    esp_bt_gap_set_device_name("Boyi Voice");
    esp_bt_io_cap_t cap=ESP_BT_IO_CAP_NONE;
    esp_bt_gap_set_security_param(ESP_BT_SP_IOCAP_MODE,&cap,sizeof(cap));
    esp_bt_gap_register_callback(pairing);
    esp_hf_client_register_callback(hf_event);
    ESP_ERROR_CHECK(esp_hf_client_init());
    esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE,ESP_BT_NON_DISCOVERABLE);
    static char line[960]; size_t n=0;
    bool discard=false;
    uint32_t last=0;
    while(true) {
        uint8_t buf[128];
        int count=uart_read_bytes(UART_PORT,buf,sizeof(buf),pdMS_TO_TICKS(20));
        for(int i=0;i<count;i++) {
            if(buf[i]=='\n') {
                line[n]=0;
                if(discard) report("ERROR UART_FRAME");
                else if(n && line[0]=='@') command(line+1);
                n=0; discard=false;
            } else if(n<sizeof(line)-1 && buf[i]) line[n++]=(char)buf[i];
            else discard=true;
        }
        uint32_t ms=now_ms();
        if(lost) { lost=false; report("ERROR USB_QUEUE"); clear_audio(); }
        if(invalid_rx) { invalid_rx=false; report("ERROR RX_SIZE"); clear_audio(); }
        if(pair_until && (int32_t)(ms-pair_until)>0) set_pair_window(false);
        if(setup_ended && ms-setup_ended>650 && !active && !setup) {
            setup_ended=0; owned=false; report("MISSED");
        }
        if(owned && active && ms-heartbeat>6000) release_to_phone();
        if(owned && !active && !setup && ms-last_dial>10000) {owned=false; report("ERROR TIMEOUT");}
        if(!linked && !pair_until && (reconnect || ms-last>12000)) {
            reconnect=false;
            last=ms;
            esp_bd_addr_t next;
            if(select_peer(next)) esp_hf_client_connect(next);
        }
    }
}
