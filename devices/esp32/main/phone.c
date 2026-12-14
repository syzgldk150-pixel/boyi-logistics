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

#define UART_PORT UART_NUM_0
#define CAP 16384
static QueueHandle_t reports;
static esp_bd_addr_t peer;
static volatile bool linked, active, owned, handoff, lost;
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

static uint32_t now_ms(void) { return (uint32_t)(esp_timer_get_time()/1000); }
static void report(const char *event) {
    report_t r = {0};
    snprintf(r.text, sizeof(r.text), "%s", event);
    if (!xQueueSend(reports, &r, 0)) lost = true;
}
static void clear_audio(void) {
    portENTER_CRITICAL(&lock);
    head = used = drain = 0;
    portEXIT_CRITICAL(&lock);
}
// Record the actual uplink samples consumed by the HF callback, including silence.
static uint8_t played[320];
static size_t played_len;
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
    if (!n || n>sizeof(played)) { lost=true; return; }
    report_t r = {.len=n};
    memcpy(r.rx,buf,n);
    if (played_len==n) memcpy(r.tx,played,n);
    played_len=0;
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
            memcpy(peer,p->conn_stat.remote_bda,6);
            linked=true;
            esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE,ESP_BT_NON_DISCOVERABLE);
            report("LINK");
        } else if (p->conn_stat.state==ESP_HF_CLIENT_CONNECTION_STATE_DISCONNECTED) {
            linked=owned=active=handoff=false;
            rate=setup=0; clear_audio(); report("LOST");
        }
        break;
    case ESP_HF_CLIENT_CIND_CALL_SETUP_EVT: {
        int old=setup;
        setup=p->call_setup.status;
        if (setup==1 && !active && old!=1) {
            if (owned) { owned=false; report("ERROR COLLISION"); }
            report("RING");
        }
        if (old && !setup && !active) {
            owned=false; report("MISSED");
        }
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
                active=true;
                if (owned && !handoff) {
                    report("ACTIVE");
                    if (!rate) esp_hf_client_connect_audio(peer);
                } else report("MANUAL");
            }
        } else if (active) {
            active=owned=handoff=false; setup=0; clear_audio(); report("END");
        }
        break;
    case ESP_HF_CLIENT_AUDIO_STATE_EVT:
        if (p->audio_stat.state>=ESP_HF_CLIENT_AUDIO_STATE_CONNECTED) {
            rate=p->audio_stat.state==ESP_HF_CLIENT_AUDIO_STATE_CONNECTED_MSBC ? 16000:8000;
            esp_hf_client_register_data_callback(incoming,outgoing);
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
    if (evt==ESP_BT_GAP_AUTH_CMPL_EVT && p->auth_cmpl.stat==ESP_BT_STATUS_SUCCESS) {
        pair_until=0; esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE,ESP_BT_NON_DISCOVERABLE);
    }
}
static void command(char *s) {
    if (!strcmp(s,"PING")) {
        heartbeat=now_ms();
        char msg[48]; snprintf(msg,sizeof(msg),"STATE %d %d %d",linked,!!(active||owned||setup),rate);
        report(msg); return;
    }
    if (!strcmp(s,"PAIR") && !linked && !esp_bt_gap_get_bond_device_num()) {
        pair_until=now_ms()+60000;
        esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE,ESP_BT_GENERAL_DISCOVERABLE);
        return;
    }
    if (!linked) return;
    if (!strcmp(s,"TAKE") && active && owned) { release_to_phone(); return; }
    if (!strcmp(s,"STOP")) { clear_audio(); return; }
    if (!heartbeat || now_ms()-heartbeat>5500) return;
    if (!strncmp(s,"DIAL ",5) && !active && !setup && !owned && !handoff
        && strlen(s+5)==11 && s[5]=='1' && s[6]>='3' && s[6]<='9' && strspn(s+5,"0123456789")==11) {
        owned=true; last_dial=now_ms();
        if(esp_hf_client_dial(s+5)!=ESP_OK) {owned=false; report("ERROR DIAL");}
    } else if (!strcmp(s,"ANSWER") && !active && setup==1 && !owned) {
        owned=true; last_dial=now_ms();
        if (esp_hf_client_answer_call()!=ESP_OK) {owned=false; report("ERROR ANSWER");}
    } else if (!strcmp(s,"HANG") && owned && !handoff && (active || setup>1)) {
        if(esp_hf_client_reject_call()!=ESP_OK) report("ERROR HANG");
    } else if (owned && active && !handoff && !strncmp(s,"PLAY ",5)) {
        uint8_t pcm[640]; size_t n=0;
        if(mbedtls_base64_decode(pcm,sizeof(pcm),&n,(uint8_t*)s+5,strlen(s+5)) || (n%2)) { lost=true; return; }
        portENTER_CRITICAL(&lock);
        if (used+n<=CAP) {
            for(size_t i=0;i<n;i++) audio[(head+used+i)%CAP]=pcm[i];
            used+=n;
        } else lost=true;
        portEXIT_CRITICAL(&lock);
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
            memcpy(line,"@PCM ",5);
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
    uart_config_t cfg={.baud_rate=1500000,.data_bits=UART_DATA_8_BITS,.parity=UART_PARITY_DISABLE,
                       .stop_bits=UART_STOP_BITS_1,.flow_ctrl=UART_HW_FLOWCTRL_DISABLE,.source_clk=UART_SCLK_DEFAULT};
    ESP_ERROR_CHECK(uart_param_config(UART_PORT,&cfg));
    ESP_ERROR_CHECK(uart_driver_install(UART_PORT,8192,4096,0,NULL,0));
    reports=xQueueCreate(36,sizeof(report_t));
    if (!reports || xTaskCreate(send_reports,"usb-tx",5120,NULL,6,NULL)!=pdPASS) abort();
    esp_bt_controller_config_t bt=BT_CONTROLLER_INIT_CONFIG_DEFAULT();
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
    char line[960]; size_t n=0;
    uint32_t last=0;
    while(true) {
        uint8_t buf[128];
        int count=uart_read_bytes(UART_PORT,buf,sizeof(buf),pdMS_TO_TICKS(20));
        for(int i=0;i<count;i++) {
            if(buf[i]=='\n') { line[n]=0; if(n && line[0]=='@') command(line+1); n=0; }
            else if(n<sizeof(line)-1) line[n++]=(char)buf[i];
        }
        uint32_t ms=now_ms();
        if(lost) { lost=false; report("ERROR AUDIO"); clear_audio(); }
        if(pair_until && ms>pair_until) { pair_until=0; esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE,ESP_BT_NON_DISCOVERABLE); }
        if(owned && active && ms-heartbeat>6000) release_to_phone();
        if(owned && !active && !setup && ms-last_dial>10000) {owned=false; report("ERROR TIMEOUT");}
        if(!linked && ms-last>12000 && esp_bt_gap_get_bond_device_num()==1) {
            last=ms; int one=1;
            if (esp_bt_gap_get_bond_device_list(&one,&peer)==ESP_OK && one==1) esp_hf_client_connect(peer);
        }
    }
}
