from fastapi.testclient import TestClient
from app.main import app

def test_health_and_seed_data():
    with TestClient(app) as client:
        health = client.get('/api/health').json()
        assert health['status'] == 'ok'
        assert isinstance(health['voice_ready'], bool)
        doctors = client.get('/api/doctors').json()
        assert len(doctors) >= 6
        assert len({d['speciality'] for d in doctors}) >= 5

def test_booking_requires_confirmation_and_prevents_duplicate():
    with TestClient(app) as client:
        doctors = client.get('/api/doctors').json()
        slots = client.get('/api/availability', params={'doctor_id':doctors[0]['id']}).json()
        slot = slots[0]
        data = {'phone_number':'9876543210','doctor_id':doctors[0]['id'],'appointment_slot_id':slot['id'],'confirmed_phone':False,'confirmed_booking':True}
        assert client.post('/api/appointments',json=data).status_code == 400
        data.update(confirmed_phone=True)
        first = client.post('/api/appointments',json=data)
        assert first.status_code == 201
        assert first.json()['status'] == 'confirmed'
        assert client.post('/api/appointments',json=data).status_code == 409

def test_phone_validation_and_cancel_ownership():
    with TestClient(app) as client:
        doc=client.get('/api/doctors').json()[0]
        slot=client.get('/api/availability',params={'doctor_id':doc['id']}).json()[0]
        payload={'phone_number':'9876543211','doctor_id':doc['id'],'appointment_slot_id':slot['id'],'confirmed_phone':True,'confirmed_booking':True,'patient_name':'Test Patient'}
        created=client.post('/api/appointments',json=payload)
        assert created.status_code==201
        appt=created.json()
        assert client.post(f"/api/appointments/{appt['id']}/cancel",json={'phone_number':'9876543212','patient_name':'Test Patient','confirmed_phone':True,'confirmed_cancellation':True}).status_code==404
        cancelled=client.post(f"/api/appointments/{appt['id']}/cancel",json={'phone_number':'9876543211','patient_name':'Test Patient','confirmed_phone':True,'confirmed_cancellation':True})
        assert cancelled.status_code==200 and cancelled.json()['success'] is True
        assert client.post('/api/appointments/999999/cancel',json={'phone_number':'9876543211','patient_name':'Test Patient','confirmed_phone':True,'confirmed_cancellation':True}).status_code==404
        bad={**payload,'phone_number':'not a phone','appointment_slot_id':client.get('/api/availability',params={'doctor_id':doc['id']}).json()[0]['id']}
        assert client.post('/api/appointments',json=bad).status_code==422

def test_booking_idempotency_returns_same_appointment_and_rejects_key_reuse():
    with TestClient(app) as client:
        doctor=client.get('/api/doctors').json()[0]
        slots=client.get('/api/availability',params={'doctor_id':doctor['id']}).json()
        payload={'phone_number':'9876543210','doctor_id':doctor['id'],'appointment_slot_id':slots[0]['id'],'confirmed_phone':True,'confirmed_booking':True}
        first=client.post('/api/appointments',json=payload,headers={'Idempotency-Key':'test-voice-attempt-01'})
        retry=client.post('/api/appointments',json=payload,headers={'Idempotency-Key':'test-voice-attempt-01'})
        assert first.status_code==201 and retry.status_code==201
        assert first.json()['id']==retry.json()['id']
        changed={**payload,'phone_number':'9876543211'}
        assert client.post('/api/appointments',json=changed,headers={'Idempotency-Key':'test-voice-attempt-01'}).status_code==409

def test_appointment_detail_masks_phone_number():
    with TestClient(app) as client:
        doctor=client.get('/api/doctors').json()[0]
        slot=client.get('/api/availability',params={'doctor_id':doctor['id']}).json()[0]
        payload={'phone_number':'9876543210','doctor_id':doctor['id'],'appointment_slot_id':slot['id'],'confirmed_phone':True,'confirmed_booking':True}
        created=client.post('/api/appointments',json=payload).json()
        detail=client.get(f"/api/appointments/{created['id']}").json()
        assert detail['phone_number'].endswith('3210')
        assert detail['phone_number']!='+919876543210'
