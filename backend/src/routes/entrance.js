
const express = require('express');
const pool = require('../config/database');

const { sendAlertInBackground } = require('../notifier');
const { entranceAlert } = require('../notifier/alerts');

const router = express.Router();

router.post('/:entranceId', async (req, res) => {
    const { entranceId } = req.params;

    if (!/^\d{1,10}$/.test(entranceId) || Number(entranceId) > 4294967295) {
        return res.status(400).json({
            status: 'error',
            message: 'entrance_id must be an unsigned 32-bit integer',
        });
    }

    try {
        const inserted = await pool.query(
            `
                INSERT INTO entrances (entrance_id)
                VALUES ($1)
                ON CONFLICT (entrance_id) DO NOTHING
                RETURNING entrance_id, timestamp
            `,
            [entranceId]
        );

        // Duplicate = device retry after a lost ACK: reply OK, don't alert again
        if (inserted.rows.length === 0) {
            const existing = await pool.query(
                'SELECT entrance_id, timestamp FROM entrances WHERE entrance_id = $1',
                [entranceId]
            );
            const entrance = existing.rows[0];

            return res.status(200).json({
                status: 'ok',
                entrance_id: entrance.entrance_id,
                event_timestamp: new Date(entrance.timestamp).toISOString(),
                duplicate: true,
            });
        }

        const entrance = inserted.rows[0];
        const eventTimestamp = new Date(entrance.timestamp);

        console.log(
            'Entrance event received:',
            entrance.entrance_id,
            eventTimestamp.toISOString()
        );

        res.status(200).json({
            status: 'ok',
            entrance_id: entrance.entrance_id,
            event_timestamp: eventTimestamp.toISOString(),
        });

        sendAlertInBackground(entranceAlert(eventTimestamp));

    } catch (error) {
        console.error('Entrance event processing failed:', error);

        res.status(500).json({
            status: 'error',
            message: 'Failed to save entrance event',
        });
    }
});

module.exports = router;
