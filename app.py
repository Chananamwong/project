import time
import threading
from datetime import datetime
from flask import Flask, render_template, jsonify, request, redirect, url_for, Response
from flask_pymongo import PyMongo
from pymodbus.client import ModbusTcpClient
from bson.objectid import ObjectId
from ultralytics import YOLO
import cv2

# --- ส่วนที่เพิ่มเข้ามา: Imports จาก app1.py (สำหรับ PLC LOGO!) ---
import snap7
from snap7.util import get_dword

# --- Configuration หลัก ---
app = Flask(__name__)
app.config["MONGO_URI"] = "mongodb://localhost:27017/ahu_database"
mongo = PyMongo(app)

# --- Configuration สำหรับ Modbus (AHU) PLC ---
PLC_IP_ADDRESS = '192.168.0.2'
PLC_PORT = 503

# --- ส่วนที่เพิ่มเข้ามา: Configuration สำหรับ Snap7 (LOGO!) PLC ---
LOGO_PLC_IP = '192.168.0.2'  # ตั้งชื่อใหม่เพื่อไม่ให้สับสน
LOGO_RACK = 0
LOGO_SLOT = 1
LOGO_DB_NUMBER = 1 # VM Memory ใน LOGO! คือ DB1
LOGO_COUNTER_ADDRESSES = {
    'B065_Counter': 6,
    'B063_Counter': 2,
    'B074_Counter': 10
}

# --- โหลดโมเดลและตั้งค่าตัวแปร Global ---
model = YOLO("best.pt")
latest_annotated_frame = None
video_capture_active = False
camera_source = 0
camera_capture = None
camera_detection_settings_loaded = False
camera_detection_addresses = {
    'big_short': 0,
    'small_short': 0,
    'small_long': 0
}


# --- ส่วนที่เพิ่มเข้ามา: ฟังก์ชันสำหรับอ่านค่าจาก LOGO! PLC ---
def read_logo_plc_data():
    """
    ฟังก์ชันสำหรับเชื่อมต่อ LOGO! PLC และอ่านค่า DWord จาก Address ที่กำหนด
    """
    plc_client = snap7.client.Client()
    try:
        plc_client.connect(LOGO_PLC_IP, LOGO_RACK, LOGO_SLOT)
        if not plc_client.get_connected():
            print(f"ไม่สามารถเชื่อมต่อกับ LOGO! PLC ที่ {LOGO_PLC_IP} ได้")
            return None

        readings = {}
        for name, address in LOGO_COUNTER_ADDRESSES.items():
            data = plc_client.db_read(LOGO_DB_NUMBER, address, 4)
            value = get_dword(data, 0)
            readings[name] = value
        return readings

    except Exception as e:
        print(f"เกิดข้อผิดพลาดในการอ่าน LOGO! PLC: {e}")
        return None
    finally:
        if plc_client.get_connected():
            plc_client.disconnect()
        plc_client.destroy()

# วางโค้ดนี้ต่อจากฟังก์ชัน read_logo_plc_data()

def write_logo_plc_dword(address, value):
    """
    ฟังก์ชันสำหรับเชื่อมต่อ LOGO! PLC และเขียนค่า DWord ไปยัง Address ที่กำหนด
    """
    plc_client = snap7.client.Client()
    try:
        plc_client.connect(LOGO_PLC_IP, LOGO_RACK, LOGO_SLOT)
        if not plc_client.get_connected():
            print(f"ไม่สามารถเชื่อมต่อกับ LOGO! PLC ที่ {LOGO_PLC_IP} เพื่อเขียนข้อมูลได้")
            return False

        # เตรียมข้อมูล DWord (4 bytes) ที่จะเขียน
        data_to_write = bytearray(4)
        snap7.util.set_dword(data_to_write, 0, value)

        # เขียนข้อมูลไปยัง DB1 ของ LOGO!
        plc_client.db_write(LOGO_DB_NUMBER, address, data_to_write)
        print(f"เขียนค่า {value} ไปยัง Address {address} บน LOGO! PLC สำเร็จ")
        return True

    except Exception as e:
        print(f"เกิดข้อผิดพลาดในการเขียนข้อมูลไปยัง LOGO! PLC: {e}")
        return False
    finally:
        if plc_client.get_connected():
            plc_client.disconnect()
        plc_client.destroy()

# --- ฟังก์ชันสำหรับ Modbus ---
def write_ahu_command(client, address):
    if address == 0: return False
    try:
        client.write_coil(address - 1, True)
        time.sleep(0.2)
        client.write_coil(address - 1, False)
        print(f"Successfully sent command to address {address}")
        return True
    except Exception as e:
        print(f"Error writing command to address {address}: {e}")
        return False

def read_ahu_status(client, address):
    if address == 0: return False
    try:
        rr = client.read_coils(address - 1, count=1)
        if not rr.isError():
            return rr.bits[0]
        print(f"Modbus read COIL error for address {address}: {rr}")
        return False
    except Exception as e:
        print(f"Exception while reading status at address {address}: {e}")
        return False

# --- Logic ของ Scheduler ที่ทำงานเบื้องหลัง ---
def scheduler_service():
    print("Scheduler service started.")
    while True:
        now = datetime.now()
        current_hour = now.hour
        current_minute = now.minute

        with app.app_context():
            active_schedules = mongo.db.schedules.find({
                "is_enabled": True,
                "time_hour": current_hour,
                "time_minute": current_minute
            })

            for schedule in active_schedules:
                print(f"--- Triggering Schedule: {schedule['stage_type']} - Stage {schedule['stage_index']} ---")
                
                address_key = ''
                if schedule['stage_type'] == 'soft_start':
                    address_key = 'scheduled_on_m'
                elif schedule['stage_type'] == 'soft_stop':
                    address_key = 'scheduled_off_m'
                
                if not address_key:
                    continue

                client = ModbusTcpClient(PLC_IP_ADDRESS, port=PLC_PORT)
                if client.connect():
                    for ahu_id in schedule['devices']:
                        settings = mongo.db.settings.find_one({'_id': ahu_id})
                        if settings:
                            address_to_write = settings.get(address_key, 0)
                            print(f"  > Firing command for AHU {ahu_id} at address {address_to_write} for {schedule['stage_type']}")
                            write_ahu_command(client, address_to_write)
                    client.close()
                else:
                    print(f"  > Could not connect to PLC to trigger schedule.")

        time.sleep(60)

# --- ฟังก์ชันสำหรับ Video Stream และ YOLO ---
def generate_frames():
    global latest_annotated_frame, video_capture_active, camera_detection_addresses, camera_detection_settings_loaded, camera_source, camera_capture

    if not camera_detection_settings_loaded:
        with app.app_context():
            settings = mongo.db.settings.find_one({'_id': 'camera_detections'})
            if settings:
                camera_detection_addresses['big_short'] = settings.get('big_short_address', 0)
                camera_detection_addresses['small_short'] = settings.get('small_short_address', 0)
                camera_detection_addresses['small_long'] = settings.get('small_long_address', 0)
            camera_detection_settings_loaded = True
            print(f"Loaded camera detection addresses: {camera_detection_addresses}")

    if camera_capture is None or not camera_capture.isOpened():
        if camera_capture and camera_capture.isOpened():
            camera_capture.release()

        print(f"Attempting to open camera source: {camera_source}")
        camera_capture = cv2.VideoCapture(camera_source)

        if not camera_capture.isOpened():
            print(f"ไม่สามารถเปิดกล้องได้จากแหล่งที่มา: {camera_source}")
            video_capture_active = False
            return

    video_capture_active = True
    while video_capture_active:
        ret, frame = camera_capture.read()
        if not ret:
            print("ไม่สามารถรับเฟรมได้ สิ้นสุดสตรีม.")
            break

        results = model(frame, verbose=False)

        detected_classes = set()
        annotated_frame = frame
        
        if results and len(results) > 0:
            for r in results:
                if r.boxes:
                    annotated_frame = r.plot()
                    for box in r.boxes:
                        class_id = int(box.cls)
                        class_name = model.names[class_id]
                        
                        if class_name in camera_detection_addresses and camera_detection_addresses[class_name] != 0:
                            detected_classes.add(class_name)
                            print(f"Detected: {class_name}. Attempting to send Modbus command to address: {camera_detection_addresses[class_name]}")
                            try:
                                client = ModbusTcpClient(PLC_IP_ADDRESS, port=PLC_PORT)
                                if client.connect():
                                    write_ahu_command(client, camera_detection_addresses[class_name])
                                    client.close()
                                else:
                                    print(f"  > Could not connect to PLC for detection: {class_name}")
                            except Exception as e:
                                print(f"Error sending Modbus command for {class_name}: {e}")
        
        ret, buffer = cv2.imencode('.jpg', annotated_frame)
        if not ret:
            continue
        
        latest_annotated_frame = buffer.tobytes()

        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n\r\n' + latest_annotated_frame + b'\r\n')
            
    if camera_capture:
        camera_capture.release()
        camera_capture = None
    print("Video stream stopped.")


# --- Web Routes ---
@app.route('/')
def index():
    all_settings = list(mongo.db.settings.find({'_id': {'$type': 16}}).sort('_id'))
    return render_template('Device control.html', settings=all_settings)

@app.route('/schedule')
def schedule():
    schedules_cursor = mongo.db.schedules.find({'stage_type': 'soft_start'}).sort('stage_index')
    schedules_list = []
    for doc in schedules_cursor:
        doc['_id'] = str(doc['_id']) 
        schedules_list.append(doc)
    return render_template('Event_start.html', schedules=schedules_list)

@app.route('/settings', methods=['POST', 'GET'])
def settings():
    global camera_detection_settings_loaded, camera_detection_addresses

    if request.method == 'POST':
        # --- บันทึกการตั้งค่า AHU (โค้ดเดิม) ---
        for i in range(1, 11):
            default_name = f'AHU {i:02d}'
            setting_data = {
                '_id': i,
                'name': request.form.get(f'name_{i}', default_name),
                'on_address_m': int(request.form.get(f'on_address_m_{i}', 0)),
                'off_address_m': int(request.form.get(f'off_address_m_{i}', 0)),
                'output_address_q': int(request.form.get(f'output_address_q_{i}', 0)),
                'scheduled_on_m': int(request.form.get(f'scheduled_on_m_{i}', 0)),
                'scheduled_off_m': int(request.form.get(f'scheduled_off_m_{i}', 0)),
            }
            mongo.db.settings.update_one({'_id': i}, {'$set': setting_data}, upsert=True)
        
        # --- บันทึกการตั้งค่า Global Mode (โค้ดเดิม) ---
        global_manual_address = int(request.form.get('global_manual_mode_address', 0))
        global_auto_address = int(request.form.get('global_auto_mode_address', 0))
        global_start_all_address = int(request.form.get('global_start_all_address', 0))
        global_stop_all_address = int(request.form.get('global_stop_all_address', 0))

        mongo.db.settings.update_one(
            {'_id': 'global_modes'},
            {'$set': {
                'manual_mode_address': global_manual_address,
                'auto_mode_address': global_auto_address,
                'start_all_address': global_start_all_address,
                'stop_all_address': global_stop_all_address
            }},
            upsert=True
        )

        # --- บันทึกการตั้งค่า Camera Detection (โค้ดเดิม) ---
        camera_detection_data = {
            '_id': 'camera_detections',
            'big_short_address': int(request.form.get('detection_big_short_address', 0)),
            'small_short_address': int(request.form.get('detection_small_short_address', 0)),
            'small_long_address': int(request.form.get('detection_small_long_address', 0)),
        }
        mongo.db.settings.update_one(
            {'_id': 'camera_detections'},
            {'$set': camera_detection_data},
            upsert=True
        )
        camera_detection_settings_loaded = False 
        
        # --- ส่วนที่เพิ่มเข้ามา: บันทึกการตั้งค่า LOGO! Counter ---
        counter_settings_data = {
            '_id': 'logo_counter_settings',
            'b065_address': int(request.form.get('counter_b065_address', 0)),
            'b063_address': int(request.form.get('counter_b063_address', 0)),
            'b074_address': int(request.form.get('counter_b074_address', 0)),
        }
        mongo.db.settings.update_one(
            {'_id': 'logo_counter_settings'},
            {'$set': counter_settings_data},
            upsert=True
        )
        
        return redirect(url_for('settings'))
    
    # --- ส่วนของการแสดงผล (GET Request) ---
    
    # โหลดการตั้งค่า AHU (โค้ดเดิม)
    all_ahu_settings_cursor = mongo.db.settings.find({'_id': {'$type': 16}}).sort('_id')
    ahu_settings_list = list(all_ahu_settings_cursor)
    
    if len(ahu_settings_list) < 6:
        existing_ids = {s['_id'] for s in ahu_settings_list}
        for i in range(1, 7):
            if i not in existing_ids:
                mongo.db.settings.insert_one({
                    '_id': i, 'name': f'AHU {i:02d}', 'on_address_m': 0, 
                    'off_address_m': 0, 'output_address_q': 0,
                    'scheduled_on_m': 0, 'scheduled_off_m': 0,
                })
        ahu_settings_list = list(mongo.db.settings.find({'_id': {'$type': 16}}).sort('_id'))

    # โหลดการตั้งค่าอื่นๆ (โค้ดเดิม)
    global_mode_settings = mongo.db.settings.find_one({'_id': 'global_modes'}) or {}
    camera_detection_settings = mongo.db.settings.find_one({'_id': 'camera_detections'}) or {}
    
    camera_detection_addresses['big_short'] = camera_detection_settings.get('big_short_address', 0)
    camera_detection_addresses['small_short'] = camera_detection_settings.get('small_short_address', 0)
    camera_detection_addresses['small_long'] = camera_detection_settings.get('small_long_address', 0)
    camera_detection_settings_loaded = True

    # --- ส่วนที่เพิ่มเข้ามา: โหลดการตั้งค่า LOGO! Counter ---
    counter_settings = mongo.db.settings.find_one({'_id': 'logo_counter_settings'}) or {}

    return render_template('settings.html', 
                           settings=ahu_settings_list, 
                           global_mode_settings=global_mode_settings,
                           camera_detection_settings=camera_detection_settings,
                           counter_settings=counter_settings) # <-- เพิ่มตัวแปรที่นี่เพื่อส่งไปให้เทมเพลต

@app.route('/video_feed')
def video_feed():
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

# --- API Routes ---

# ส่วนที่เพิ่มเข้ามา: API สำหรับ LOGO! PLC Counter
@app.route('/api/data')
def api_data():
    data = read_logo_plc_data()
    if data:
        return jsonify(data)
    else:
        return jsonify({"error": "ไม่สามารถอ่านข้อมูลจาก PLC ได้"}), 500

# วางโค้ดนี้ต่อจาก @app.route('/api/data')
@app.route('/api/reset_logo_counters', methods=['POST'])
def api_reset_logo_counters():
    """
    API Endpoint สำหรับรีเซ็ตค่า Counter ทั้งหมดบน LOGO! PLC ให้เป็น 0
    """
    # โหลด Address ของ Counter จากฐานข้อมูล
    counter_settings_db = mongo.db.settings.find_one({'_id': 'logo_counter_settings'}) or {}

    addresses_to_reset = [
        counter_settings_db.get('b065_address', 0),
        counter_settings_db.get('b063_address', 0),
        counter_settings_db.get('b074_address', 0)
    ]

    all_success = True
    for address in addresses_to_reset:
        if address != 0:
            success = write_logo_plc_dword(address, 0)
            if not success:
                all_success = False

    if all_success:
        return jsonify({'success': True, 'message': 'รีเซ็ตค่า Counter สำเร็จ'})
    else:
        return jsonify({'success': False, 'error': 'เกิดข้อผิดพลาดในการรีเซ็ตค่าบางรายการบน PLC'}), 500

@app.route('/api/get_schedules/<schedule_type>')
def api_get_schedules(schedule_type):
    schedules_cursor = mongo.db.schedules.find({'stage_type': schedule_type}).sort('stage_index')
    schedules_list = []
    for doc in schedules_cursor:
        doc['_id'] = str(doc['_id']) 
        schedules_list.append(doc)
    return jsonify(schedules_list)

@app.route('/api/save_schedule', methods=['POST'])
def api_save_schedule():
    data = request.get_json()
    schedule_type = data.get('type')
    stages = data.get('stages')

    if not schedule_type or stages is None:
        return jsonify({'success': False, 'error': 'Missing data'}), 400

    for stage in stages:
        stage['stage_type'] = schedule_type
    mongo.db.schedules.delete_many({'stage_type': schedule_type})
    if stages:
        mongo.db.schedules.insert_many(stages)

    return jsonify({'success': True, 'message': 'Schedule saved successfully!'})

@app.route('/api/delete_schedule/<stage_id>', methods=['POST'])
def api_delete_schedule(stage_id):
    try:
        result = mongo.db.schedules.delete_one({'_id': ObjectId(stage_id)})
        if result.deleted_count > 0:
            return jsonify({'success': True, 'message': 'Stage deleted.'})
        else:
            return jsonify({'success': False, 'error': 'Stage not found.'}), 404
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    
@app.route('/api/control_mode/<string:mode_type>', methods=['POST'])
def api_control_mode(mode_type):
    if mode_type not in ['manual', 'auto']: return jsonify({"success": False, "error": "Invalid mode type"}), 400
    global_settings = mongo.db.settings.find_one({'_id': 'global_modes'})
    if not global_settings: return jsonify({"success": False, "error": "Global mode settings not found"}), 404
    address_to_write = global_settings.get(f'{mode_type}_mode_address', 0)
    if address_to_write == 0: return jsonify({"success": False, "error": f"{mode_type.capitalize()} mode address not configured"}), 400
    
    try:
        client = ModbusTcpClient(PLC_IP_ADDRESS, port=PLC_PORT)
        if client.connect():
            success = write_ahu_command(client, address_to_write)
            client.close()
            if success: return jsonify({"success": True, "message": f"Switched to {mode_type} mode"})
    except Exception as e: return jsonify({"success": False, "error": f"Internal server error: {e}"}), 500
    return jsonify({"success": False, "error": "Failed to send mode command"}), 500

@app.route('/api/control_ahu/<int:ahu_id>/<string:action>', methods=['POST'])
def api_control_ahu(ahu_id, action):
    if action not in ['on', 'off']: return jsonify({"success": False, "error": "Invalid action"}), 400
    ahu_settings = mongo.db.settings.find_one({'_id': ahu_id})
    if not ahu_settings: return jsonify({"success": False, "error": "AHU settings not found"}), 404
    address_to_write = ahu_settings.get(f'{action}_address_m', 0)
    if address_to_write == 0: return jsonify({"success": False, "error": f"Address for {action.upper()} not configured"}), 400
    
    try:
        client = ModbusTcpClient(PLC_IP_ADDRESS, port=PLC_PORT)
        if client.connect():
            success = write_ahu_command(client, address_to_write)
            client.close()
            if success: return jsonify({"success": True, "message": f"AHU {ahu_id} turned {action}"})
    except Exception as e: return jsonify({"success": False, "error": f"Internal server error: {e}"}), 500
    return jsonify({"success": False, "error": f"Failed to send {action} command"}), 500

@app.route('/api/control_global/<string:action>', methods=['POST'])
def api_control_global(action):
    if action not in ['start_all', 'stop_all']: return jsonify({"success": False, "error": "Invalid global action"}), 400
    global_settings = mongo.db.settings.find_one({'_id': 'global_modes'})
    if not global_settings: return jsonify({"success": False, "error": "Global mode settings not found"}), 404
    address_to_write = global_settings.get(f'{action}_address', 0)
    if address_to_write == 0: return jsonify({"success": False, "error": f"Address for {action} not configured"}), 400

    try:
        client = ModbusTcpClient(PLC_IP_ADDRESS, port=PLC_PORT)
        if client.connect():
            success = write_ahu_command(client, address_to_write)
            client.close()
            if success: return jsonify({"success": True, "message": f"Command '{action}' sent."})
    except Exception as e: return jsonify({"success": False, "error": f"Internal server error: {e}"}), 500
    return jsonify({"success": False, "error": f"Failed to send '{action}' command."}), 500

@app.route('/api/ahu_status')
def api_ahu_status():
    statuses = {}
    try:
        client = ModbusTcpClient(PLC_IP_ADDRESS, port=PLC_PORT)
        if client.connect():
            all_ahu_settings = mongo.db.settings.find({'_id': {'$type': 16}})
            for setting in all_ahu_settings:
                is_on = read_ahu_status(client, setting.get('output_address_q', 0))
                statuses[f'ahu_{setting["_id"]}'] = {'is_on': is_on}
            client.close()
            return jsonify(statuses)
    except Exception as e: return jsonify({"error": f"Internal server error: {e}"}), 500
    return jsonify({"error": "Cannot connect to PLC for status"}), 500

@app.route('/api/set_camera_source', methods=['POST'])
def set_camera_source():
    global camera_source, camera_capture
    data = request.get_json()
    new_source = data.get('source')
    if new_source is None: return jsonify({"success": False, "error": "Missing 'source' parameter"}), 400

    try: new_source = int(new_source)
    except ValueError: pass

    if new_source != camera_source:
        print(f"Changing camera source from {camera_source} to {new_source}")
        camera_source = new_source
        if camera_capture and camera_capture.isOpened():
            camera_capture.release()
            camera_capture = None

    return jsonify({"success": True, "message": f"Camera source set to {new_source}"})

@app.route('/api/get_camera_source')
def get_camera_source():
    global camera_source
    return jsonify({"current_source": camera_source})


if __name__ == '__main__':
    scheduler_thread = threading.Thread(target=scheduler_service, daemon=True)
    scheduler_thread.start()
    
    app.run(debug=True, host='0.0.0.0', port=5000)