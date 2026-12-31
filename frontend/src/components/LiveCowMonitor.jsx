import React from 'react';
import { formatHours } from '../utils';
import {
  Chart as ChartJS,
  CategoryScale,
  LinearScale,
  PointElement,
  LineElement,
  Title,
  Tooltip,
  Legend,
  ArcElement,
  Filler
} from 'chart.js';
import { Line, Doughnut } from 'react-chartjs-2';

ChartJS.register(
  CategoryScale,
  LinearScale,
  PointElement,
  LineElement,
  Title,
  Tooltip,
  Legend,
  ArcElement,
  Filler
);

import { useConfig } from '../context/ConfigContext';

export default function LiveCowMonitor({ currentData, accelBuffer, theme }) {
  const { activities, loading } = useConfig();

  if (!currentData || loading) {
    return (
      <div className="glass-panel" style={{ padding: '3rem', textAlign: 'center' }}>
        <i className="fa-solid fa-satellite-dish fa-spin" style={{ fontSize: '2.5rem', color: 'var(--accent-emerald)', marginBottom: '1rem' }}></i>
        <h3 style={{ color: 'var(--text-primary)', fontFamily: 'var(--font-display)', fontWeight: 800 }}>CONNECTING TO LIVESTOCK NODE...</h3>
        <p style={{ color: 'var(--text-muted)', fontSize: '0.875rem', marginTop: '0.5rem' }}>Synchronizing real-time telemetry from collar sensor node.</p>
      </div>
    );
  }

  const actData = currentData.currentActivity || {};
  const health = (typeof currentData.healthStatus === 'object' ? currentData.healthStatus : null) ||
                 (typeof currentData.health_metrics === 'object' ? currentData.health_metrics : {}) || {};
  const ml = currentData.ml_inference || currentData.ml_predictions || {};

  const healthDecision = health.health_risk_decision || 
                         (typeof currentData.healthStatus === 'string' ? currentData.healthStatus : 'NO_DATA');
  
  const riskClass = String(healthDecision || 'no-data').toLowerCase().replace('_', '-');

  const hasMonitoredToday = (typeof health.monitoredHoursToday === 'number' && health.monitoredHoursToday > 0) || (typeof health.ruminationHoursToday === 'number' && health.ruminationHoursToday > 0);
  const isStale = Boolean(!hasMonitoredToday && (currentData.isStale || health.monitoredHoursToday === 0));

  // Detect current activity key
  let currentActKey = null;
  if (!isStale) {
    if (actData.code) {
      currentActKey = actData.code;
    } else if (ml.activity?.code) {
      currentActKey = ml.activity.code;
    } else if (ml.activity?.primary_activity) {
      currentActKey = ml.activity.primary_activity;
    } else if (typeof currentData.currentActivity === 'string') {
      currentActKey = currentData.currentActivity;
    } else if ((health.movingHoursToday || 0) > (health.ruminationHoursToday || 0)) {
      currentActKey = 'MOV';
    } else if ((health.feedingHoursToday || 0) > (health.ruminationHoursToday || 0)) {
      currentActKey = 'FEP';
    } else if ((health.ruminationHoursToday || 0) > 0) {
      currentActKey = 'RUS';
    }
  }

  const act = isStale
    ? { code: '--', name: 'No Recent Data', color: '#94A3B8', icon: 'fa-pause' }
    : (currentActKey ? (activities[currentActKey] || actData || { code: currentActKey, name: currentActKey, color: '#94A3B8', icon: 'fa-pause' }) : { code: '--', name: 'No Recent Data', color: '#94A3B8', icon: 'fa-pause' });

  const isHeatFlagged = !isStale && Boolean(health.isHeatDetected);
  const estrusPct = isStale ? 0 : Number(health.estrusProbabilityPercent || 0);
  const estrusAlertLevel = isStale
    ? 'NORMAL'
    : (health.estrusAlertLevel || ml.heat_detection?.alert_level || (isHeatFlagged ? 'HIGH' : (estrusPct >= 45 ? 'MODERATE' : 'NORMAL')));

  const isHighRisk = !isStale && (
                     healthDecision === 'HIGH_RISK' ||
                     healthDecision === 'ESTRUS_ALERT' ||
                     isHeatFlagged);

  const gridLineColor = theme === 'light' ? 'rgba(0, 0, 0, 0.06)' : 'rgba(255, 255, 255, 0.06)';
  const chartTickColor = theme === 'light' ? '#475569' : '#94A3B8';

  // Accelerometer Live 3-Axis Stream
  const accelDataObj = accelBuffer || currentData.accelBuffer || {};
  const accelChartData = {
    labels: accelDataObj.labels || [],
    datasets: [
      {
        label: 'X (Lateral Acceleration)',
        data: accelDataObj.x || [],
        borderColor: '#38BDF8',
        backgroundColor: 'rgba(56, 189, 248, 0.05)',
        borderWidth: 2,
        pointRadius: 0,
        tension: 0.35,
        fill: false
      },
      {
        label: 'Y (Longitudinal Acceleration)',
        data: accelDataObj.y || [],
        borderColor: '#34D399',
        backgroundColor: 'rgba(52, 211, 153, 0.05)',
        borderWidth: 2,
        pointRadius: 0,
        tension: 0.35,
        fill: false
      },
      {
        label: 'Z (Vertical Acceleration)',
        data: accelDataObj.z || [],
        borderColor: '#A78BFA',
        backgroundColor: 'rgba(167, 139, 250, 0.05)',
        borderWidth: 2,
        pointRadius: 0,
        tension: 0.35,
        fill: false
      },
      {
        label: 'Magnitude |a|',
        data: accelDataObj.magnitude || accelDataObj.mag || [],
        borderColor: '#FBBF24',
        borderDash: [4, 4],
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0.35,
        fill: false
      }
    ]
  };

  const accelChartOptions = {
    responsive: true,
    maintainAspectRatio: false,
    animation: { duration: 0 },
    scales: {
      x: {
        grid: { color: gridLineColor, drawBorder: false },
        ticks: { color: chartTickColor, maxTicksLimit: 8, font: { family: 'JetBrains Mono', size: 10, weight: '600' } }
      },
      y: {
        grid: { color: gridLineColor, drawBorder: false },
        ticks: { color: chartTickColor, font: { family: 'JetBrains Mono', size: 10, weight: '600' } }
      }
    },
    plugins: {
      legend: {
        position: 'top',
        align: 'end',
        labels: {
          color: theme === 'light' ? '#1E293B' : '#E2E8F0',
          boxWidth: 10,
          boxHeight: 10,
          font: { family: 'Inter', size: 11, weight: '700' },
          padding: 12
        }
      },
      tooltip: {
        backgroundColor: theme === 'light' ? '#FFFFFF' : '#09140F',
        titleColor: theme === 'light' ? '#0F172A' : '#FFFFFF',
        bodyColor: theme === 'light' ? '#334155' : '#E2E8F0',
        borderColor: 'rgba(52, 211, 153, 0.4)',
        borderWidth: 1,
        titleFont: { family: 'Inter', size: 11, weight: '700' },
        bodyFont: { family: 'JetBrains Mono', size: 11 },
        padding: 8
      }
    }
  };

  // Activity Donut Chart Config (4 validated ML classes)
  const rumHours = Number(health.ruminationHoursToday || 0);
  const lyingHours = Number(health.lyingHoursToday || 0);
  const feedHours = Number(health.feedingHoursToday || 0);
  const monitoredHours = Number(health.monitoredHoursToday || 0);
  const standingHours = health.standingRestHoursToday !== undefined
    ? Number(health.standingRestHoursToday || 0)
    : +Math.max(0, monitoredHours - (rumHours + lyingHours + feedHours)).toFixed(2);

  const pieData = {
    labels: ['Ruminating (RUS)', 'Lying Rest (REL)', 'Standing Rest (RES)', 'Feeding (FEP)'],
    datasets: [{
      data: [
        rumHours,
        lyingHours,
        standingHours,
        feedHours
      ],
      backgroundColor: [
        activities?.RUS?.color || '#06B6D4',
        activities?.REL?.color || '#8B5CF6',
        activities?.RES?.color || '#64748B',
        activities?.FEP?.color || '#10B981'
      ],
      borderColor: theme === 'light' ? '#FFFFFF' : 'rgba(8, 18, 13, 0.95)',
      borderWidth: 2,
      hoverOffset: 6
    }]
  };

  const pieOptions = {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { 
        position: 'bottom', 
        labels: { 
          color: theme === 'light' ? '#0F172A' : '#38BDF8', 
          font: { family: 'Inter', size: 11, weight: '700' },
          padding: 10,
          boxWidth: 10,
          boxHeight: 10
        } 
      },
      tooltip: {
        backgroundColor: theme === 'light' ? '#FFFFFF' : '#09140F',
        titleColor: theme === 'light' ? '#0F172A' : '#FFFFFF',
        bodyColor: theme === 'light' ? '#334155' : '#E2E8F0',
        borderColor: 'rgba(52, 211, 153, 0.4)',
        borderWidth: 1,
        titleFont: { family: 'Inter', size: 11, weight: '700' },
        bodyFont: { family: 'Inter', size: 11 },
        padding: 8
      }
    },
    cutout: '72%'
  };

  const latestT = currentData.liveTelemetry || { x: 0, y: 0, z: 0, magnitude: 0 };
  const anomalyScore = ml.anomaly_detection?.score || 0;
  const confidence = ml.activity?.confidence ? ml.activity.confidence * 100 : (actData.confidence || 0);
  const classProbs = ml.activity?.probabilities || null;
  const activityKeys = Object.keys(activities || {}).length > 0 ? Object.keys(activities) : ['RUS', 'FEP', 'REL', 'RES'];

  return (
    <div>
      {/* Hero Status Card (Active Cattle Profile) */}
      <div className={`hero-status-card health-${riskClass}`} style={{ marginBottom: '1.25rem' }}>
        <div className="cow-profile-header">
          <div className="cow-avatar">
            <img src="/cow-logo.png" alt="Cow Logo" style={{ width: '100%', height: '100%', objectFit: 'contain' }} />
          </div>
          <div className="cow-info-main">
            <h2>{currentData.cowName || `Device #${currentData.device_id}`} <span style={{ color: 'var(--text-muted)', fontSize: '0.95rem', fontWeight: 700 }}>({currentData.tagNumber || `TAG-${currentData.device_id}`})</span></h2>
            <div className="cow-meta-badges">
              <span className="meta-chip"><i className="fa-solid fa-microchip" style={{ marginRight: '0.35rem', color: 'var(--accent-sky)' }}></i>Node: {currentData.device_id}</span>
              <span className={`meta-chip source-chip ${currentData.source === 'aws_api' || String(currentData.cowId || '').startsWith('aws-') ? 'aws' : 'db'}`}>
                {currentData.source === 'aws_api' || String(currentData.cowId || '').startsWith('aws-') ? (
                  <><i className="fa-solid fa-cloud" style={{ marginRight: '0.35rem', color: '#F59E0B' }}></i>Aws</>
                ) : (
                  <><i className="fa-solid fa-database" style={{ marginRight: '0.35rem', color: '#38BDF8' }}></i>Gatewayless</>
                )}
              </span>
              {currentData.breed && currentData.breed !== 'CowNeck Collar Cow' && (
                <span className="meta-chip"><i className="fa-solid fa-dna" style={{ marginRight: '0.35rem', color: 'var(--accent-purple)' }}></i>{currentData.breed}</span>
              )}
              <span className={`health-badge ${(!hasMonitoredToday && (isStale || healthDecision === 'NO_DATA')) ? 'NO_DATA' : healthDecision}`}>
                {(!hasMonitoredToday && (isStale || healthDecision === 'NO_DATA')) ? 'NO DATA' : String(healthDecision).replace('_', ' ')}
              </span>
            </div>
          </div>
        </div>
        <div className="current-activity-box">
          <div className="activity-label-sm">CURRENT BEHAVIOUR STATE</div>
          <div className="activity-badge-hero">
            <i className={`fa-solid ${act.icon || 'fa-question'}`} style={{ color: act.color }}></i> {act.name || (!hasMonitoredToday ? 'No Recent Data' : 'Active / Moving')}
          </div>
          <div className="activity-duration-tag">
            <i className="fa-solid fa-brain" style={{ color: 'var(--accent-emerald)', marginRight: '0.25rem' }}></i>
            CONFIDENCE: <strong style={{ color: 'var(--text-primary)' }}>{!hasMonitoredToday ? '0.0' : Number(confidence).toFixed(1)}%</strong>
          </div>
        </div>
      </div>

      {/* Critical Health Warning Alert Banner - only if active data today */}
      {isHighRisk && !isStale && (health.monitoredHoursToday || 0) > 0 && healthDecision !== 'NO_DATA' && (
        <div className="alert-banner danger">
          <div className="alert-icon"><i className="fa-solid fa-triangle-exclamation"></i></div>
          <div className="alert-content">
            <h4>CRITICAL HEALTH ATTENTION REQUIRED</h4>
            <p>
              {health.healthRecommendation || 'Health risk detected by ML model. Action needed: Physically examine the animal immediately.'}
            </p> 
          </div>
        </div>
      )}

      {!isHighRisk && !isStale && (health.monitoredHoursToday || 0) > 0 && healthDecision === 'MONITOR' && (
        <div className="alert-banner warning">
          <div className="alert-icon"><i className="fa-solid fa-triangle-exclamation"></i></div>
          <div className="alert-content">
            <h4>HEALTH MONITORING ADVISORY</h4>
            <p>{health.healthRecommendation || 'Some health metrics require attention. Continue monitoring.'}</p>
          </div>
        </div>
      )}
      
      {(!hasMonitoredToday && (isStale || (health.monitoredHoursToday || 0) === 0 || healthDecision === 'NO_DATA')) && (
        <div className="alert-banner" style={{ background: 'rgba(100, 116, 139, 0.15)', border: '1px solid rgba(100, 116, 139, 0.3)', color: 'var(--text-primary)' }}>
          <div className="alert-icon" style={{ color: '#64748b' }}><i className="fa-solid fa-clock"></i></div>
          <div className="alert-content">
            <h4>NO TELEMETRY RECORDED TODAY</h4>
            <p>{health.healthRecommendation || 'No sensor telemetry received today for this collar node. Metrics and diagnostics will activate when fresh data arrives.'}</p>
          </div>
        </div>
      )}

      {/* Top Grid: 6 KPI Metric Cards with Original Names & Dual-Theme High Contrast */}
      <div className="grid-top-stats">
        
        {/* Card 1: Inference / Current Activity */}
        <div className="metric-card card-gradient-1">
          <div className="metric-header">
            <div className="metric-icon-box" style={{ background: 'rgba(14, 165, 233, 0.25)', color: 'var(--accent-sky)' }}>
              <i className="fa-solid fa-satellite-dish"></i>
            </div>
            <span className="kpi-badge badge-inference">
              INFERENCE
            </span>
          </div>
          <div>
            <div className="metric-value">{isStale ? '--' : (act.code || '--')}</div>
            <div className="metric-title">CURRENT ACTIVITY</div>
            <div className="metric-footer">{isStale ? 'ML Engine OFFLINE' : 'ML Engine ACTIVE'}</div>
          </div>
        </div>

        {/* Card 2: Vital / Rumination Total */}
        <div className="metric-card card-gradient-2">
          <div className="metric-header">
            <div className="metric-icon-box" style={{ background: 'rgba(16, 185, 129, 0.25)', color: 'var(--accent-emerald)' }}>
              <i className="fa-solid fa-arrows-spin"></i>
            </div>
            <span className="kpi-badge badge-vital">
              VITAL
            </span>
          </div>
          <div>
            <div className="metric-value">
              {formatHours(health.ruminationHoursToday)}
            </div>
            <div className="metric-title">RUMINATION TOTAL</div>
            <div className="metric-footer">{(health.movingHoursToday || 0) > 0 ? `Active: ${formatHours(health.movingHoursToday)} • Target: 8-10 hrs` : 'Target: 8-10 hrs'}</div>
          </div>
        </div>

        {/* Card 3: Rest / Lying Rest Hours */}
        <div className="metric-card card-gradient-3">
          <div className="metric-header">
            <div className="metric-icon-box" style={{ background: 'rgba(139, 92, 246, 0.25)', color: 'var(--accent-purple)' }}>
              <i className="fa-solid fa-bed"></i>
            </div>
            <span className="kpi-badge badge-rest">
              REST
            </span>
          </div>
          <div>
            <div className="metric-value">
              {formatHours(health.lyingHoursToday)}
            </div>
            <div className="metric-title">RESTING TOTAL</div>
            <div className="metric-footer">Comfort Index (REL+RES)</div>
          </div>
        </div>

        {/* Card 4: Thermal / Estrus Probability */}
        <div className="metric-card card-gradient-4">
          <div className="metric-header">
            <div className="metric-icon-box" style={{ background: 'rgba(245, 158, 11, 0.25)', color: 'var(--accent-amber)' }}>
              <i className="fa-solid fa-temperature-arrow-up"></i>
            </div>
            <span className="kpi-badge badge-thermal">
              THERMAL
            </span>
          </div>
          <div>
            <div className="metric-value" style={{ color: isHeatFlagged ? 'var(--accent-rose)' : (estrusAlertLevel === 'MODERATE' ? 'var(--accent-amber)' : 'var(--text-primary)') }}>
              {estrusPct}%
            </div>
            <div className="metric-title">ESTRUS PROBABILITY</div>
            <div className="metric-footer">
              {isStale
                ? 'No Telemetry Today'
                : (isHeatFlagged
                    ? 'Estrus Confirmed (Sustained)'
                    : (estrusAlertLevel === 'MODERATE' ? 'Mild Restlessness — Monitor' : 'Normal (Not in Heat)'))}
            </div>
          </div>
        </div>

        {/* Card 5: Uplink / Packets Buffered */}
        <div className="metric-card card-gradient-5">
          <div className="metric-header">
            <div className="metric-icon-box" style={{ background: 'rgba(6, 182, 212, 0.25)', color: 'var(--accent-cyan)' }}>
              <i className="fa-solid fa-network-wired"></i>
            </div>
            <span className="kpi-badge badge-uplink">
              UPLINK
            </span>
          </div>
          <div>
            <div className="metric-value">{isStale ? 0 : (currentData?.totalPacketsToday || currentData?.packetsBuffered || accelDataObj.labels?.length || 0)}</div>
            <div className="metric-title">PACKETS BUFFERED</div>
            <div className="metric-footer">{currentData?.totalPacketsToday ? `Today's Ingested: ${currentData.totalPacketsToday}` : 'Rolling Window Size (80)'}</div>
          </div>
        </div>

        {/* Card 6: Anomaly / Isolation Forest Score */}
        <div className="metric-card card-gradient-6">
          <div className="metric-header">
            <div className="metric-icon-box" style={{ background: 'rgba(20, 184, 166, 0.25)', color: 'var(--accent-teal)' }}>
              <i className="fa-solid fa-bug"></i>
            </div>
            <span className="kpi-badge badge-anomaly">
              ANOMALY
            </span>
          </div>
          <div>
            <div className="metric-value" style={{ color: !isStale && anomalyScore > 0.5 ? 'var(--accent-rose)' : 'var(--text-primary)' }}>
              {isStale ? '--' : (typeof anomalyScore === 'number' ? anomalyScore.toFixed(3) : anomalyScore)}
            </div>
            <div className="metric-title">ISOLATION FOREST SCORE</div>
            <div className="metric-footer">{isStale ? 'Engine Idle (Offline)' : 'Threshold dependent'}</div>
          </div>
        </div>

      </div>

      {/* Telemetry Charts Bento Row */}
      <div className="grid-telemetry">
        
        {/* 10 Hz Real-Time Accelerometer Chart */}
        <div className="glass-panel">
          <div className="card-header-box">
            <div className="card-title">
              <i className="fa-solid fa-wave-square" style={{ color: 'var(--accent-cyan)' }}></i>
              RAW XYZ MOTION TELEMETRY (10 HZ LIVE STREAM)
            </div>
            <div className={`status-pill ${isStale ? 'offline' : 'streaming'}`} style={isStale ? { background: 'rgba(100, 116, 139, 0.15)', borderColor: 'rgba(100, 116, 139, 0.3)', color: 'var(--text-muted)' } : {}}>
              <span className={isStale ? '' : 'pulse-dot'} style={isStale ? { width: '8px', height: '8px', borderRadius: '50%', background: '#64748b', display: 'inline-block', marginRight: '0.4rem' } : {}}></span>
              {isStale ? 'OFFLINE' : 'STREAMING'}
            </div>
          </div>
          <div className="card-body">
            <div style={{ height: '260px', position: 'relative' }}>
              <Line data={accelChartData} options={accelChartOptions} />
            </div>

            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginTop: '0.85rem', paddingTop: '0.75rem', borderTop: '1px solid var(--border-subtle)', flexWrap: 'wrap', gap: '0.5rem' }}>
              <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                <span className="code-badge" style={{ background: 'rgba(56, 189, 248, 0.2)', color: 'var(--accent-sky)', border: '1px solid var(--accent-sky)' }}>X: {Number(latestT.x || 0).toFixed(2)} m/s²</span>
                <span className="code-badge" style={{ background: 'rgba(52, 211, 153, 0.2)', color: 'var(--accent-emerald)', border: '1px solid var(--accent-emerald)' }}>Y: {Number(latestT.y || 0).toFixed(2)} m/s²</span>
                <span className="code-badge" style={{ background: 'rgba(167, 139, 250, 0.2)', color: 'var(--accent-purple)', border: '1px solid var(--accent-purple)' }}>Z: {Number(latestT.z || 0).toFixed(2)} m/s²</span>
                <span className="code-badge" style={{ background: 'rgba(251, 191, 36, 0.2)', color: 'var(--accent-amber)', border: '1px solid var(--accent-amber)' }}>|a|: {Number(latestT.magnitude || 0).toFixed(2)} m/s²</span>
              </div>
              <div style={{ color: 'var(--text-muted)', fontSize: '0.725rem', fontFamily: 'var(--font-mono)', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
                {latestT.timestamp && (
                  <span style={{ color: 'var(--accent-emerald)', display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                    <i className="fa-solid fa-satellite-dish"></i>
                    LAST PACKET: {new Date(latestT.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
                  </span>
                )}
                <span>PAYLOAD: 80 SAMPLES / 240 BYTES</span>
              </div>
            </div>
          </div>
        </div>

        {/* Actual Behavior Matrix Donut Chart */}
        <div className="glass-panel" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
          <div className="card-header-box">
            <div className="card-title">
              <i className="fa-solid fa-chart-pie" style={{ color: 'var(--accent-amber)' }}></i>
              ACTUAL BEHAVIOR MATRIX (TODAY)
            </div>
          </div>
          <div className="card-body" style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: '210px' }}>
            {monitoredHours === 0 ? (
              <div style={{ textAlign: 'center', padding: '1.5rem', color: 'var(--text-muted)' }}>
                <i className="fa-solid fa-chart-pie" style={{ fontSize: '2.5rem', opacity: 0.35, marginBottom: '0.75rem', display: 'block' }}></i>
                <div style={{ fontWeight: 700, fontSize: '0.875rem', color: 'var(--text-secondary)' }}>No Activity Recorded Today</div>
                <div style={{ fontSize: '0.75rem', marginTop: '0.25rem', maxWidth: '220px' }}>Collar node has not transmitted telemetry packets for today yet.</div>
              </div>
            ) : (
              <Doughnut data={pieData} options={pieOptions} />
            )}
          </div>
          <div style={{ padding: '0.75rem 1rem', borderTop: '1px solid var(--border-subtle)', background: 'var(--bg-elevated)', textAlign: 'center', borderRadius: '0 0 var(--radius-md) var(--radius-md)' }}>
            <span style={{ color: monitoredHours === 0 ? 'var(--text-muted)' : 'var(--accent-emerald)', fontWeight: 800, fontSize: '0.75rem', fontFamily: 'var(--font-mono)' }}>
              <i className={`fa-solid ${monitoredHours === 0 ? 'fa-pause' : 'fa-circle-check'}`} style={{ marginRight: '0.35rem' }}></i>
              {monitoredHours === 0 ? 'NO TELEMETRY RECORDED TODAY' : 'CONTINUOUS DIAGNOSTICS ACTIVE'}
            </span>
          </div>
        </div>

      </div>

      {/* Activity Classifications Legend (Validated High-Precision Classes) */}
      <div className="glass-panel" style={{ padding: '1.15rem 1.4rem' }}>
        <div style={{ fontSize: '0.825rem', fontWeight: 800, color: 'var(--text-primary)', marginBottom: '0.85rem', display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem', textTransform: 'uppercase', letterSpacing: '0.04em', fontFamily: 'var(--font-display)' }}>
          <span style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <i className="fa-solid fa-tags" style={{ color: 'var(--accent-cyan)' }}></i>
            VALIDATED ML CLASSIFICATION LABELS ({activityKeys.length} CLASSES — v{ml.model_version || '3.0.0'}):
          </span>
          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)', fontWeight: 600, textTransform: 'none' }}>
            ETC & insufficient-data classes removed for balanced precision
          </span>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '0.65rem' }}>
          {activityKeys.map((key) => {
            const item = activities[key] || { code: key, name: key, color: '#94A3B8', icon: 'fa-question' };
            const isCurrent = key === currentActKey;
            const probPct = !isStale && classProbs && classProbs[key] !== undefined ? Math.round(classProbs[key] * 100) : null;
            return (
              <div 
                key={key} 
                style={{ 
                  display: 'flex', 
                  alignItems: 'center', 
                  justifyContent: 'space-between',
                  gap: '0.6rem', 
                  padding: '0.55rem 0.75rem', 
                  borderRadius: 'var(--radius-sm)', 
                  background: isCurrent ? (theme === 'light' ? '#e2f2e6' : 'linear-gradient(90deg, rgba(16, 185, 129, 0.25) 0%, rgba(6, 182, 212, 0.15) 100%)') : 'var(--bg-elevated)', 
                  border: isCurrent ? '1px solid var(--accent-emerald)' : '1px solid var(--border-subtle)',
                  fontSize: '0.8rem',
                  transition: 'all 0.2s ease'
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                  <div style={{ width: '26px', height: '26px', borderRadius: '4px', background: `${item.color}25`, color: item.color, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '0.78rem', flexShrink: 0 }}>
                    <i className={`fa-solid ${item.icon}`}></i>
                  </div>
                  <div>
                    <strong style={{ color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>{item.code}:</strong>{' '}
                    <span style={{ color: isCurrent ? 'var(--accent-emerald)' : 'var(--text-secondary)', fontWeight: isCurrent ? 800 : 600 }}>{item.name}</span>
                  </div>
                </div>
                {probPct !== null && (
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '0.75rem', fontWeight: 800, color: isCurrent ? 'var(--accent-emerald)' : 'var(--text-muted)' }}>
                    {probPct}%
                  </span>
                )}
              </div>
            );
          })}
        </div>
      </div>

    </div>
  );
}
