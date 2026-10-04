// Initialize Map
const map = L.map('map').setView([37.8, -96], 4); // Center of US

L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '© OpenStreetMap contributors'
}).addTo(map);

// State
const state = {
    geoTypes: [],
    selectedType: null,
    geographies: [],
    selectedGeoId: null,
    geoJsonLayer: null
};

// DOM Elements
const typeSelect = document.getElementById('geo-type-select');
const idSelect = document.getElementById('geo-id-select');

// Fetch Geography Types
async function fetchGeoTypes() {
    try {
        const response = await fetch('/api/geography/types');
        const types = await response.json();
        state.geoTypes = types;
        renderTypeOptions();
    } catch (error) {
        console.error('Error fetching types:', error);
    }
}

function renderTypeOptions() {
    typeSelect.innerHTML = '<option value="">Select Type...</option>';
    state.geoTypes.forEach(type => {
        const option = document.createElement('option');
        option.value = type.id;
        option.textContent = type.name;
        typeSelect.appendChild(option);
    });
}

// Event Listeners
typeSelect.addEventListener('change', async (e) => {
    const typeId = e.target.value;
    state.selectedType = typeId;
    idSelect.disabled = true;
    idSelect.innerHTML = '<option value="">Loading...</option>';

    if (typeId) {
        try {
            const response = await fetch(`/api/geography/${typeId}`);
            const data = await response.json();
            // TODO: Handle actual list response
            console.log(data);
            idSelect.innerHTML = '<option value="">Select ID... (Not Implemented)</option>';
            idSelect.disabled = false;
        } catch (error) {
            console.error('Error fetching geographies:', error);
            idSelect.innerHTML = '<option value="">Error</option>';
        }
    } else {
        idSelect.innerHTML = '<option value="">Select ID...</option>';
        idSelect.disabled = true;
    }
});

// Initial Load
fetchGeoTypes();
