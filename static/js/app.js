// static/js/app.js
document.addEventListener('DOMContentLoaded', function() {

    const API_STATUS_URL = '/api/ahu_status';
    const API_CONTROL_URL = '/api/control_ahu/'; 
    const API_CONTROL_MODE_URL = '/api/control_mode/'; 
    const API_CONTROL_GLOBAL_URL = '/api/control_global/'; // API for global Start/Stop control
    const POLLING_RATE_MS = 2000;

    function updateAHUCard(ahuId, isOn) {
        const card = document.getElementById(`ahu-${ahuId}`);
        if (card) {
            if (isOn) {
                card.classList.add('is-on');
            } else {
                card.classList.remove('is-on');
            }
        }
    }

    async function fetchAndUpdateAllStatuses() {
        try {
            const response = await fetch(API_STATUS_URL);
            if (!response.ok) {
                console.error('Failed to fetch status from server.');
                return;
            }
            const data = await response.json();
            
            if (data.error) {
                 console.error('API Error:', data.error);
                 return;
            }

            for (const key in data) {
                const ahuId = key.split('_')[1];
                const status = data[key];
                updateAHUCard(ahuId, status.is_on);
            }
        } catch (error) {
            console.error('Error polling for status:', error);
        }
    }

    async function handleAhuControlButtonClick(event) { // เปลี่ยนชื่อฟังก์ชันเพื่อให้ชัดเจนขึ้น
        const button = event.currentTarget;
        const ahuId = button.dataset.ahuId;
        const action = button.dataset.action; // 'on' or 'off'

        try {
            const response = await fetch(`${API_CONTROL_URL}${ahuId}/${action}`, {
                method: 'POST',
            });
            const result = await response.json();

            if (result.success) {
                console.log(`Command '${action}' sent for AHU ${ahuId}`);
                // รอสักครู่แล้วดึงสถานะใหม่เพื่อให้ PLC มีเวลาทำงาน
                setTimeout(fetchAndUpdateAllStatuses, 500);
            } else {
                alert(`Error: ${result.error}`);
            }
        } catch (error) {
            console.error(`Error sending '${action}' command:`, error);
            alert('An error occurred. Could not send command.');
        }
    }

    // Function to handle mode button clicks (Manual/Auto)
    async function handleModeButtonClick(event) {
        const button = event.currentTarget;
        const mode = button.dataset.mode; // 'manual' or 'auto'

        try {
            // Remove 'active' class from all tab buttons
            document.querySelectorAll('.tab-button').forEach(btn => {
                btn.classList.remove('active');
            });
            // Add 'active' class to the clicked button
            button.classList.add('active');

            const response = await fetch(`${API_CONTROL_MODE_URL}${mode}`, {
                method: 'POST',
            });
            const result = await response.json();

            if (result.success) {
                console.log(`Switched to ${mode} mode.`);
                // Optionally, update UI further based on mode
            } else {
                alert(`Error switching to ${mode} mode: ${result.error}`);
            }
        } catch (error) {
            console.error(`Error sending ${mode} mode command:`, error);
            alert('An error occurred. Could not send mode command.');
        }
    }

    // Function to handle global Start All/Stop All button clicks
    async function handleGlobalControlButtonClick(event) {
        const button = event.currentTarget;
        const action = button.dataset.action; // 'start_all' or 'stop_all'

        try {
            const response = await fetch(`${API_CONTROL_GLOBAL_URL}${action}`, { // ใช้ API ที่ถูกต้อง
                method: 'POST',
            });
            const result = await response.json();

            if (result.success) {
                console.log(`Global command '${action}' sent.`);
                setTimeout(fetchAndUpdateAllStatuses, 500); // Poll for status after command
            } else {
                alert(`Error: ${result.error}`);
            }
        } catch (error) {
            console.error(`Error sending global command '${action}':`, error);
            alert('An error occurred. Could not send global command.');
        }
    }

    function updateTime() {
        const timeDisplay = document.getElementById('time-display');
        if (timeDisplay) {
            const now = new Date();
            const timeString = now.toLocaleTimeString('en-GB');
            timeDisplay.textContent = `Time ${timeString}`;
        }
    }

    // --- Setup ---
    // เปลี่ยน selector สำหรับปุ่ม ON/OFF ของแต่ละ AHU
    document.querySelectorAll('.ahu-card .control-button').forEach(button => {
        button.addEventListener('click', handleAhuControlButtonClick); // เรียกใช้ฟังก์ชันใหม่
    });

    // Add event listeners for mode buttons
    document.querySelectorAll('.tab-button').forEach(button => {
        button.addEventListener('click', handleModeButtonClick);
    });

    // Add event listeners for global Start All/Stop All buttons
    document.querySelectorAll('.global-control-buttons .control-button').forEach(button => {
        button.addEventListener('click', handleGlobalControlButtonClick);
    });

    // เริ่มดึงข้อมูลสถานะและตั้งเวลาอัปเดต
    fetchAndUpdateAllStatuses();
    setInterval(fetchAndUpdateAllStatuses, POLLING_RATE_MS);

    // เริ่มแสดงผลเวลาและอัปเดตทุกวินาที
    updateTime();
    setInterval(updateTime, 1000);
});