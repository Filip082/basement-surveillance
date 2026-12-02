
const express = require('express');
const pool = require('../config/database');

const { sendAlertInBackground } = require('../notifier');
const { entranceAlert } = require('../notifier/alerts');

const router = express.Router();

router.post('/', async (req, res) => {
    const { entrance_id: entranceId } = req.body;

    if (
        typeof entranceId !== 'string' ||
        entranceId.trim().length === 0
    ) {
        return res.status(400).json({
            status: 'error',
            message: 'entrance_id is required',
        });
    }

    try {
        const result = await pool.query(
            `
                INSERT INTO entrances (entrance_id)
                VALUES ($1)
                RETURNING entrance_id, timestamp
            `,
            [entranceId.trim()]
        );

        const entrance = result.rows[0];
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
