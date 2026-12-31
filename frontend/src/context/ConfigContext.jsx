import React, { createContext, useContext, useState, useEffect } from 'react';
import { API_BASE } from '../config/api';

const ConfigContext = createContext();

export function useConfig() {
  return useContext(ConfigContext);
}

// Validated high-precision activity classes (ML v3.0.0)
// Removed: ETC (non-activity), MOV/LCK/ATT/DEF/URI (insufficient/poor CV),
// and g-unit-only DRN/FES/GRZ/SLT/BMN/ESC (incompatible sensor orientation).
const DEFAULT_ACTIVITIES = {
  RUS: { code: 'RUS', name: 'Ruminating', color: '#06B6D4', icon: 'fa-arrows-spin', category: 'Digestion' },
  FEP: { code: 'FEP', name: 'Feeding', color: '#10B981', icon: 'fa-bowl-food', category: 'Nutrition' },
  REL: { code: 'REL', name: 'Lying Rest', color: '#8B5CF6', icon: 'fa-bed', category: 'Rest' },
  RES: { code: 'RES', name: 'Standing Rest', color: '#64748B', icon: 'fa-pause', category: 'Rest' },
};

export function ConfigProvider({ children, apiBase }) {
  const [activities, setActivities] = useState(DEFAULT_ACTIVITIES);
  const [modelInfo, setModelInfo] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    const fetchConfig = async () => {
      try {
        const targetBase = apiBase !== undefined ? apiBase : API_BASE;
        const [actRes, infoRes] = await Promise.all([
          fetch(`${targetBase}/api/config/activities`),
          fetch(`${targetBase}/api/config/model-info`).catch(() => null),
        ]);
        const data = await actRes.json();
        if (data.success && data.activities && Object.keys(data.activities).length > 0) {
          setActivities(data.activities);
        } else {
          setActivities(DEFAULT_ACTIVITIES);
        }
        if (infoRes && infoRes.ok) {
          const infoData = await infoRes.json();
          if (infoData.success) setModelInfo(infoData);
        }
      } catch (error) {
        console.error('Failed to fetch activity configuration, using fallback:', error);
        setActivities(DEFAULT_ACTIVITIES);
      } finally {
        setLoading(false);
      }
    };

    fetchConfig();
  }, [apiBase]);

  return (
    <ConfigContext.Provider value={{ activities, modelInfo, loading }}>
      {children}
    </ConfigContext.Provider>
  );
}
