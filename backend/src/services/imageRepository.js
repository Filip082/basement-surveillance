
const pool = require('../config/database');

async function saveImageMetadata(filePath, entranceId) {
    const query = `
        INSERT INTO images (file_path, entrance_id)
        VALUES ($1, $2)
        RETURNING id, file_path, entrance_id, created_at
    `;

    const values = [filePath, entranceId];

    const result = await pool.query(query, values);

    return result.rows[0];
}

async function getAllImages(from = null, to = null) {
    let query = `
        SELECT
            images.id,
            images.file_path,
            images.entrance_id,
            COALESCE(entrances.timestamp, images.created_at) AS event_timestamp,
            images.created_at
        FROM images
        LEFT JOIN entrances ON images.entrance_id = entrances.entrance_id
    `;

    const conditions = [];
    const values = [];

    if (from) {
        values.push(from);
        conditions.push(`COALESCE(entrances.timestamp, images.created_at) >= $${values.length}::timestamptz`);
    }

    if (to) {
        values.push(to);
        conditions.push(`COALESCE(entrances.timestamp, images.created_at) <= $${values.length}::timestamptz`);
    }

    if (conditions.length > 0) {
        query += ` WHERE ${conditions.join(' AND ')}`;
    }

    query += ` ORDER BY COALESCE(entrances.timestamp, images.created_at) DESC`;

    const result = await pool.query(query, values);

    return result.rows;
}

async function getImageById(id) {
    const query = `
        SELECT
            images.id,
            images.file_path,
            images.entrance_id,
            COALESCE(entrances.timestamp, images.created_at) AS event_timestamp,
            images.created_at
        FROM images
        LEFT JOIN entrances ON images.entrance_id = entrances.entrance_id
        WHERE images.id = $1
    `;

    const result = await pool.query(query, [id]);

    return result.rows[0] || null;
}

async function deleteImageById(id) {
    const query = `
        DELETE FROM images
        WHERE id = $1
        RETURNING id, file_path
    `;

    const result = await pool.query(query, [id]);

    return result.rows[0] || null;
}

async function getOldestImage() {
    const query = `
        SELECT
            images.id,
            images.file_path,
            images.entrance_id,
            COALESCE(entrances.timestamp, images.created_at) AS event_timestamp,
            images.created_at
        FROM images
        LEFT JOIN entrances ON images.entrance_id = entrances.entrance_id
        ORDER BY COALESCE(entrances.timestamp, images.created_at) ASC, images.created_at ASC, images.id ASC
        LIMIT 1
    `;

    const result = await pool.query(query);

    return result.rows[0] || null;
}

module.exports = {
    saveImageMetadata,
    getAllImages,
    getImageById,
    deleteImageById,
    getOldestImage,
};
